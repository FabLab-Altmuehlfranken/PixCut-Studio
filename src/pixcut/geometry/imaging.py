"""Raster loading and background removal ("magic wand").

Every asset is normalised to an RGBA ``PIL.Image``. Background removal turns
background pixels transparent, and from then on cutline tracing only ever looks
at the alpha channel.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import List, Optional, Tuple

import numpy as np
from PIL import Image, ImageOps

# Images bigger than this are downscaled for background analysis; the
# resulting alpha is upscaled back with smooth interpolation.
_WAND_MAX_PX = 1600


@dataclass
class BackgroundSettings:
    # auto  : use existing transparency; for opaque images, wand from the border
    #         when the border is a near-uniform colour, otherwise keep everything
    # none  : keep the image as-is (an opaque image becomes a full rectangle)
    # alpha : use the image's own transparency only
    # wand  : flood-select similar colours, from the border and/or seed points
    mode: str = "auto"
    tolerance: float = 12.0  # CIE76 delta-E in Lab; ~2.3 is a "just noticeable" difference
    softness: float = 4.0  # delta-E ramp above the tolerance for anti-aliased edges
    contiguous: bool = True  # only regions connected to the seeds/border
    from_border: bool = True  # treat every border pixel as a seed
    seeds: List[Tuple[float, float]] = field(default_factory=list)  # normalised (0..1) coords
    keep_seeds: List[Tuple[float, float]] = field(default_factory=list)  # regions forced to stay
    shrink_px: float = 0.0  # erode the remaining alpha to remove halo fringes
    alpha_threshold: int = 128  # pixels with alpha above this count as content

    @classmethod
    def from_dict(cls, d: Optional[dict]) -> "BackgroundSettings":
        if not d:
            return cls()
        known = {f for f in cls.__dataclass_fields__}
        clean = {k: v for k, v in d.items() if k in known}
        for key in ("seeds", "keep_seeds"):
            if key in clean:
                clean[key] = [(float(p[0]), float(p[1])) for p in clean[key]]
        return cls(**clean)

    def to_dict(self) -> dict:
        return asdict(self)


def load_raster(data: bytes) -> Image.Image:
    """Decode raster bytes into an RGBA image with EXIF orientation applied."""
    import io

    img = Image.open(io.BytesIO(data))
    img = ImageOps.exif_transpose(img)
    if img.mode in ("P", "LA", "L", "1") and "transparency" in img.info:
        img = img.convert("RGBA")
    return img.convert("RGBA")


def image_dpi(data: bytes) -> Optional[float]:
    """Physical resolution embedded in the file, if plausible."""
    import io

    try:
        with Image.open(io.BytesIO(data)) as img:
            dpi = img.info.get("dpi")
    except Exception:
        return None
    if not dpi:
        return None
    try:
        val = float(dpi[0])
    except (TypeError, ValueError, IndexError):
        return None
    # 72/96 DPI are placeholders written by most tools, not real intent.
    if val < 100 or val > 2400:
        return None
    return val


def has_transparency(img: Image.Image, min_fraction: float = 0.002) -> bool:
    alpha = np.asarray(img.getchannel("A"))
    return float((alpha < 250).mean()) >= min_fraction


def _rgb_to_lab(rgb: np.ndarray) -> np.ndarray:
    from skimage.color import rgb2lab

    return rgb2lab(rgb.astype(np.float32) / 255.0).astype(np.float32)


def _border_is_uniform(lab: np.ndarray, alpha: np.ndarray, tolerance: float) -> bool:
    border = np.concatenate([lab[0], lab[-1], lab[:, 0], lab[:, -1]])
    border_a = np.concatenate([alpha[0], alpha[-1], alpha[:, 0], alpha[:, -1]])
    border = border[border_a > 128]
    if len(border) < 8:
        return False
    ref = np.median(border, axis=0)
    dist = np.linalg.norm(border - ref, axis=1)
    return float((dist <= tolerance).mean()) >= 0.85


def _seed_colors(lab: np.ndarray, seeds_px: List[Tuple[int, int]]) -> List[np.ndarray]:
    h, w = lab.shape[:2]
    out = []
    for x, y in seeds_px:
        x0, x1 = max(0, x - 1), min(w, x + 2)
        y0, y1 = max(0, y - 1), min(h, y + 2)
        out.append(lab[y0:y1, x0:x1].reshape(-1, 3).mean(axis=0))
    return out


def _to_px(seeds: List[Tuple[float, float]], w: int, h: int) -> List[Tuple[int, int]]:
    return [
        (int(np.clip(round(fx * (w - 1)), 0, w - 1)), int(np.clip(round(fy * (h - 1)), 0, h - 1)))
        for fx, fy in seeds
    ]


def _wand_background(rgba: np.ndarray, s: BackgroundSettings) -> np.ndarray:
    """Return a float32 'background-ness' map in 0..1 (1 = remove)."""
    from scipy import ndimage

    h, w = rgba.shape[:2]
    lab = _rgb_to_lab(rgba[..., :3])
    alpha = rgba[..., 3]

    seed_px = _to_px(s.seeds, w, h)
    colours = _seed_colors(lab, seed_px)
    if s.from_border:
        border = np.concatenate([lab[0], lab[-1], lab[:, 0], lab[:, -1]])
        border_a = np.concatenate([alpha[0], alpha[-1], alpha[:, 0], alpha[:, -1]])
        border = border[border_a > 128]
        if len(border):
            colours.append(np.median(border, axis=0))
    if not colours:
        return np.zeros((h, w), np.float32)

    dist = np.full((h, w), np.inf, np.float32)
    for c in colours:
        dist = np.minimum(dist, np.linalg.norm(lab - c, axis=2))

    tol = max(0.0, float(s.tolerance))
    soft = max(0.01, float(s.softness))
    core = dist <= tol  # definitely background-coloured
    reach = dist <= tol + soft  # coloured close enough to be an edge pixel

    if s.contiguous:
        labels, _ = ndimage.label(reach)
        wanted = set()
        for x, y in seed_px:
            if reach[y, x]:
                wanted.add(int(labels[y, x]))
        if s.from_border:
            edge = np.concatenate([labels[0], labels[-1], labels[:, 0], labels[:, -1]])
            edge_core = np.concatenate([core[0], core[-1], core[:, 0], core[:, -1]])
            wanted.update(int(v) for v in edge[edge_core])
        wanted.discard(0)
        if not wanted:
            return np.zeros((h, w), np.float32)
        region = np.isin(labels, list(wanted))
    else:
        region = reach

    bg = np.clip((tol + soft - dist) / soft, 0.0, 1.0)
    bg[~region] = 0.0

    if s.keep_seeds:
        keep_px = _to_px(s.keep_seeds, w, h)
        labels, _ = ndimage.label(bg > 0.5)
        for x, y in keep_px:
            lab_id = labels[y, x]
            if lab_id:
                bg[labels == lab_id] = 0.0
    return bg.astype(np.float32)


def remove_background(img: Image.Image, s: BackgroundSettings) -> Image.Image:
    """Apply background settings and return a new RGBA image."""
    mode = s.mode
    if mode == "auto":
        if has_transparency(img):
            mode = "alpha"
        else:
            small = _downscale(img)
            arr = np.asarray(small)
            lab = _rgb_to_lab(arr[..., :3])
            mode = "wand" if _border_is_uniform(lab, arr[..., 3], s.tolerance) else "none"

    if mode == "none":
        out = img.copy()
        out.putalpha(255)
        return out
    if mode == "alpha":
        out = img.copy()
    elif mode == "wand":
        small = _downscale(img)
        bg = _wand_background(np.asarray(small), s)
        bg_img = Image.fromarray((bg * 255).astype(np.uint8), "L")
        if bg_img.size != img.size:
            bg_img = bg_img.resize(img.size, Image.BILINEAR)
        alpha = np.asarray(img.getchannel("A")).astype(np.float32)
        keep = 1.0 - np.asarray(bg_img).astype(np.float32) / 255.0
        out = img.copy()
        out.putalpha(Image.fromarray(np.clip(alpha * keep, 0, 255).astype(np.uint8), "L"))
    else:
        raise ValueError(f"unknown background mode {s.mode!r}")

    if s.shrink_px > 0:
        out = _shrink_alpha(out, s.shrink_px)
    return out


def resolved_mode(img: Image.Image, s: BackgroundSettings) -> str:
    """What 'auto' resolves to for this image (shown in the UI)."""
    if s.mode != "auto":
        return s.mode
    if has_transparency(img):
        return "alpha"
    small = _downscale(img)
    arr = np.asarray(small)
    return "wand" if _border_is_uniform(_rgb_to_lab(arr[..., :3]), arr[..., 3], s.tolerance) else "none"


def _shrink_alpha(img: Image.Image, px: float) -> Image.Image:
    from scipy import ndimage

    alpha = np.asarray(img.getchannel("A"))
    inside = alpha > 0
    dist = ndimage.distance_transform_edt(inside)
    factor = np.clip(dist - px, 0.0, 1.0)
    out = img.copy()
    out.putalpha(Image.fromarray((alpha * factor).astype(np.uint8), "L"))
    return out


def _downscale(img: Image.Image) -> Image.Image:
    w, h = img.size
    scale = min(1.0, _WAND_MAX_PX / max(w, h))
    if scale >= 1.0:
        return img
    return img.resize((max(1, round(w * scale)), max(1, round(h * scale))), Image.LANCZOS)


def content_mask(img: Image.Image, alpha_threshold: int = 128) -> np.ndarray:
    """Boolean mask of sticker content (True = keep)."""
    return np.asarray(img.getchannel("A")) > alpha_threshold
