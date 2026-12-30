"""Cutline generation: content mask -> smooth, sticker-like cut polygons.

Why the reference outlines looked jagged: it traced the raw pixel mask with
marching squares and offset it with *mitre* joins, so every pixel stair-step
and every spike of the artwork ended up in the cut. Here the outline is built
the way a sticker designer would draw it:

1. **Offset** the content by the border width with an exact Euclidean
   distance transform, which gives perfectly round expansion.
2. **Close** with a disc of the *rounding* radius, which fills inlets and gaps
   narrower than the disc so the outline flows around concavities instead
   of following every wiggle.
3. **Merge** (optional, per image). Keep closing up to ``merge_mm`` until one
   piece remains, then join any pieces still apart with smooth bridges, so
   lettering becomes one sticker instead of single letters.
4. **Vectorise** at sub-pixel accuracy, **smooth** the outline with a circular
   Gaussian along its arc length, and simplify.

All geometry returned is in millimetres in the image-local frame: origin at
the image's top-left corner, x right, y down, the image spanning
[0, width_mm] x [0, height_mm].
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, replace
from typing import List, Literal, Optional, Tuple, get_args

import numpy as np
from shapely import affinity
from shapely.geometry import LineString, MultiPolygon, Polygon, box
from shapely.geometry.base import BaseGeometry
from shapely.ops import nearest_points, unary_union

from ..cpu import CPU

CutShape = Literal["contour", "convex", "rounded_rect", "circle", "frame", "none"]
SHAPES = get_args(CutShape)

_MAX_WORK_PX = 1800  # longest side of the working raster
_MAX_PX_PER_MM = 12.0
_MIN_PX_PER_MM = 3.0


@dataclass
class CutSettings:
    # contour      : follows the artwork (default)
    # convex       : convex hull around the artwork
    # rounded_rect : rounded rectangle around the artwork
    # circle       : smallest circle around the artwork
    # frame        : rounded rectangle on the image frame (photo stickers)
    # none         : print only, no cut for this sticker
    shape: str = "contour"
    offset_mm: float = 1.0  # border between artwork and cut
    rounding_mm: float = 4.0  # inlets narrower than ~2x this are bridged over
    smooth_mm: float = 4.0  # fills waviness up to this scale; never cuts closer (0 = off)
    merge: bool = True  # one outline for all parts of the image
    merge_mm: float = 6.0  # gaps up to this are closed organically before bridging
    fill_holes: bool = True  # no inner cuts (e.g. the hole of an "O")
    corner_radius_mm: float = 3.0  # rounded_rect / frame
    min_island_mm2: float = 0.5  # ignore specks smaller than this
    border_color: Optional[str] = None  # fill the border area with a colour when printing
    text_blocks: bool = True  # with merge: enclose each detected line of text as one block
    # The mm values above are meant for the image's default size; a sticker
    # placed larger or smaller gets them scaled by the same factor. Off: the
    # same mm values at every size.
    scale_with_size: bool = True

    @classmethod
    def from_dict(cls, d: Optional[dict]) -> "CutSettings":
        if not d:
            return cls()
        known = set(cls.__dataclass_fields__)
        s = cls(**{k: v for k, v in d.items() if k in known})
        if s.shape not in SHAPES:
            raise ValueError(f"unknown cut shape {s.shape!r}")
        return s

    def to_dict(self) -> dict:
        return asdict(self)

    def for_width(self, width_mm: float, reference_width_mm: float) -> "CutSettings":
        """The settings to use for a sticker ``width_mm`` wide, when the mm
        values were chosen for ``reference_width_mm``."""
        if not self.scale_with_size or reference_width_mm <= 0:
            return self
        f = width_mm / reference_width_mm
        if abs(f - 1.0) < 1e-6:
            return self
        return replace(
            self,
            offset_mm=self.offset_mm * f,
            rounding_mm=self.rounding_mm * f,
            smooth_mm=self.smooth_mm * f,
            merge_mm=self.merge_mm * f,
            corner_radius_mm=self.corner_radius_mm * f,
            min_island_mm2=self.min_island_mm2 * f * f,
        )


# Borders thinner than this risk the cut touching the artwork (print/cut
# registration); the sheet check warns about them.
THIN_BORDER_MM = 0.5

# Largest distance between a true curve and its polyline. The cutter steps in
# 0.025 mm, so this is invisible in the cut and on screen at any zoom.
ARC_TOL_MM = 0.003


def arc_quad_segs(radius_mm: float, tol_mm: float = ARC_TOL_MM) -> int:
    """Segments per quarter circle so a radius-``radius_mm`` arc deviates
    from the true arc by at most ``tol_mm``."""
    if radius_mm <= tol_mm:
        return 4
    step = 2.0 * math.acos(1.0 - tol_mm / radius_mm)  # angle per segment
    return max(4, min(512, int(math.ceil((math.pi / 2.0) / step))))


def circle(cx: float, cy: float, r: float) -> Polygon:
    from shapely.geometry import Point

    return Point(cx, cy).buffer(r, quad_segs=arc_quad_segs(r))


# ---------------------------------------------------------------------------
# Raster morphology with exact discs (Euclidean distance transforms)
# ---------------------------------------------------------------------------

def _edt(mask: np.ndarray) -> np.ndarray:
    from scipy import ndimage

    return ndimage.distance_transform_edt(mask)


def _dilate(mask: np.ndarray, r_px: float) -> np.ndarray:
    if r_px <= 0:
        return mask
    return _edt(~mask) <= r_px


def _erode(mask: np.ndarray, r_px: float) -> np.ndarray:
    if r_px <= 0:
        return mask
    return _edt(mask) > r_px


def _close(mask: np.ndarray, r_px: float) -> np.ndarray:
    if r_px <= 0:
        return mask
    return _erode(_dilate(mask, r_px), r_px)


def _n_components(mask: np.ndarray) -> int:
    from scipy import ndimage

    _, n = ndimage.label(mask)
    return int(n)


# ---------------------------------------------------------------------------
# Vectorisation
# ---------------------------------------------------------------------------

def _ring_area(pts: np.ndarray) -> float:
    x, y = pts[:, 0], pts[:, 1]
    return 0.5 * float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))


def vectorize(mask: np.ndarray, px_per_mm: float, origin_px: Tuple[float, float] = (0.0, 0.0),
              blur_px: float = 0.7) -> BaseGeometry:
    """Boolean mask -> polygons (with holes) in mm, at sub-pixel accuracy.

    ``origin_px`` is the pixel-edge coordinate that maps to 0 mm (padding).
    """
    from scipy import ndimage
    from skimage.measure import find_contours

    if not mask.any():
        return Polygon()
    field = np.pad(mask.astype(np.float32), 2)
    if blur_px > 0:
        field = ndimage.gaussian_filter(field, blur_px)
    rings = []
    for c in find_contours(field, 0.5):
        if len(c) < 4:
            continue
        # (row, col) of pixel centres in the padded array -> pixel-edge coords
        pts = np.column_stack([c[:, 1] - 2 + 0.5, c[:, 0] - 2 + 0.5])
        pts[:, 0] = (pts[:, 0] - origin_px[0]) / px_per_mm
        pts[:, 1] = (pts[:, 1] - origin_px[1]) / px_per_mm
        area = abs(_ring_area(pts))
        if area < (1.0 / px_per_mm) ** 2:
            continue
        rings.append((area, pts))
    return _even_odd(rings)


def _even_odd(rings: List[Tuple[float, np.ndarray]]) -> BaseGeometry:
    """Assemble non-crossing closed rings into polygons by nesting depth."""
    rings.sort(key=lambda t: -t[0])
    polys = [Polygon(p) for _, p in rings]
    polys = [p if p.is_valid else p.buffer(0) for p in polys]
    parent = [-1] * len(polys)
    for i, p in enumerate(polys):
        if p.is_empty:
            continue
        rep = p.representative_point()
        # smallest (latest in sorted order) earlier ring containing it
        for j in range(i - 1, -1, -1):
            if not polys[j].is_empty and polys[j].contains(rep):
                parent[i] = j
                break
    depth = [0] * len(polys)
    for i in range(len(polys)):
        if parent[i] >= 0:
            depth[i] = depth[parent[i]] + 1
    out = []
    for i, p in enumerate(polys):
        if p.is_empty or depth[i] % 2:
            continue
        holes = [polys[k] for k in range(len(polys)) if parent[k] == i and not polys[k].is_empty]
        shell = p
        for h in holes:
            shell = shell.difference(h)
        out.append(shell)
    return unary_union(out) if out else Polygon()


# ---------------------------------------------------------------------------
# Outline smoothing
# ---------------------------------------------------------------------------

def _smooth_ring(coords: np.ndarray, sigma_mm: float, step_mm: float = 0.05) -> np.ndarray:
    from scipy.ndimage import gaussian_filter1d

    pts = np.asarray(coords, dtype=float)
    if np.allclose(pts[0], pts[-1]):
        pts = pts[:-1]
    if len(pts) < 4:
        return np.asarray(coords)
    seg = np.linalg.norm(np.diff(np.vstack([pts, pts[:1]]), axis=0), axis=1)
    perim = float(seg.sum())
    if perim <= 0:
        return np.asarray(coords)
    n = max(16, int(perim / step_mm))
    s = np.concatenate([[0.0], np.cumsum(seg)])
    t = np.linspace(0.0, perim, n, endpoint=False)
    closed = np.vstack([pts, pts[:1]])
    x = np.interp(t, s, closed[:, 0])
    y = np.interp(t, s, closed[:, 1])
    if sigma_mm > 0:
        sig = sigma_mm / (perim / n)
        x = gaussian_filter1d(x, sig, mode="wrap")
        y = gaussian_filter1d(y, sig, mode="wrap")
    out = np.column_stack([x, y])
    return np.vstack([out, out[:1]])


def _spline_ring(coords: np.ndarray, noise_mm: float, out_step_mm: float = 0.02) -> np.ndarray:
    """Fit a closed smoothing spline that stays within the tracing noise.

    A traced outline follows the pixel grid: along nearly axis-aligned
    stretches it runs flat for several millimetres, then steps by a pixel.
    Gaussian smoothing strong enough to hide that also shrinks small curves.
    A periodic cubic smoothing spline with an error budget of about half a
    pixel instead recovers the underlying smooth curve: the staircase lies
    within the budget, real shape changes do not, and the result is curvature
    continuous, so circles come out as circles.
    """
    from scipy.interpolate import splev, splprep

    pts = np.asarray(coords, dtype=float)
    if np.allclose(pts[0], pts[-1]):
        pts = pts[:-1]
    # drop consecutive duplicates (splprep needs distinct points)
    keep = np.r_[True, np.any(np.abs(np.diff(pts, axis=0)) > 1e-9, axis=1)]
    pts = pts[keep]
    if len(pts) < 8:
        return np.asarray(coords)
    closed = np.vstack([pts, pts[:1]])
    seg = np.linalg.norm(np.diff(closed, axis=0), axis=1)
    perim = float(seg.sum())
    if perim <= 0:
        return np.asarray(coords)
    u = np.concatenate([[0.0], np.cumsum(seg)]) / perim
    try:
        tck, _ = splprep([closed[:, 0], closed[:, 1]], u=u, s=len(closed) * noise_mm ** 2, per=1, k=3, quiet=2)
    except Exception:
        return _smooth_ring(coords, 0.3)
    n = max(64, int(perim / out_step_mm))
    x, y = splev(np.linspace(0.0, 1.0, n, endpoint=False), tck)
    out = np.column_stack([x, y])
    return np.vstack([out, out[:1]])


def smooth_geometry(geom: BaseGeometry, noise_mm: float, simplify_mm: float = ARC_TOL_MM) -> BaseGeometry:
    """Smooth traced outlines (see ``_spline_ring``) and thin the result to
    ``simplify_mm`` chord accuracy."""
    polys = []
    for p in _polygons(geom):
        shell = _spline_ring(np.asarray(p.exterior.coords), noise_mm)
        holes = [_spline_ring(np.asarray(r.coords), noise_mm) for r in p.interiors]
        q = Polygon(shell, [h for h in holes if len(h) >= 4])
        if not q.is_valid:
            q = q.buffer(0)
        polys.append(q)
    out = unary_union(polys) if polys else Polygon()
    if simplify_mm > 0:
        out = out.simplify(simplify_mm, preserve_topology=True)
    return out


def _polygons(geom: BaseGeometry) -> List[Polygon]:
    if geom is None or geom.is_empty:
        return []
    if isinstance(geom, Polygon):
        return [geom]
    if isinstance(geom, MultiPolygon):
        return list(geom.geoms)
    if hasattr(geom, "geoms"):
        out: List[Polygon] = []
        for g in geom.geoms:
            out.extend(_polygons(g))
        return out
    return []


# ---------------------------------------------------------------------------
# Merging leftover pieces with bridges
# ---------------------------------------------------------------------------

def bridge_parts(geom: BaseGeometry, width_mm: float, fillet_mm: float) -> BaseGeometry:
    """Join separate polygons into one along a minimum spanning tree."""
    parts = _polygons(geom)
    if len(parts) <= 1:
        return geom
    n = len(parts)
    in_tree = [False] * n
    in_tree[0] = True
    best = [(math.inf, -1)] * n
    for j in range(1, n):
        best[j] = (parts[0].distance(parts[j]), 0)
    bridges = []
    for _ in range(n - 1):
        j = min((k for k in range(n) if not in_tree[k]), key=lambda k: best[k][0])
        i = best[j][1]
        a, b = nearest_points(parts[i], parts[j])
        bridges.append(LineString([a, b]).buffer(width_mm / 2.0, quad_segs=arc_quad_segs(width_mm / 2.0)))
        in_tree[j] = True
        for k in range(n):
            if not in_tree[k]:
                d = parts[j].distance(parts[k])
                if d < best[k][0]:
                    best[k] = (d, j)
    merged = unary_union(parts + bridges)
    if fillet_mm > 0:
        q = arc_quad_segs(fillet_mm)
        merged = merged.buffer(fillet_mm, quad_segs=q).buffer(-fillet_mm, quad_segs=q)
    return merged


def keep_exteriors(geom: BaseGeometry) -> BaseGeometry:
    return unary_union([Polygon(p.exterior) for p in _polygons(geom)])


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------

def working_resolution(size_mm: Tuple[float, float], mask_shape: Tuple[int, int], margin_mm: float) -> float:
    w_mm, h_mm = size_mm
    src_px_per_mm = mask_shape[1] / max(w_mm, 1e-6)
    r = min(_MAX_PX_PER_MM, _MAX_WORK_PX / (max(w_mm, h_mm) + 2 * margin_mm))
    r = min(r, max(src_px_per_mm, _MIN_PX_PER_MM))
    return max(r, 1.0)


def _resample_mask(mask: np.ndarray, out_w: int, out_h: int) -> np.ndarray:
    from PIL import Image

    img = Image.fromarray(mask.astype(np.uint8) * 255, "L")
    img = img.resize((max(1, out_w), max(1, out_h)), Image.BILINEAR)
    return np.asarray(img) >= 128


def _remove_specks(mask: np.ndarray, min_px: float) -> np.ndarray:
    from scipy import ndimage

    if min_px <= 1:
        return mask
    labels, n = ndimage.label(mask)
    if n == 0:
        return mask
    sizes = ndimage.sum_labels(mask, labels, index=np.arange(1, n + 1))
    keep = np.zeros(n + 1, bool)
    keep[1:] = sizes >= min_px
    return keep[labels]


def frame_shape(w_mm: float, h_mm: float, offset_mm: float, corner_mm: float) -> Polygon:
    x0, y0, x1, y1 = -offset_mm, -offset_mm, w_mm + offset_mm, h_mm + offset_mm
    return rounded_box(x0, y0, x1, y1, corner_mm)


def rounded_box(x0: float, y0: float, x1: float, y1: float, r: float) -> Polygon:
    r = max(0.0, min(r, (x1 - x0) / 2.0 - 1e-6, (y1 - y0) / 2.0 - 1e-6))
    if x1 <= x0 or y1 <= y0:
        return Polygon()
    if r <= 0:
        return box(x0, y0, x1, y1)
    return box(x0 + r, y0 + r, x1 - r, y1 - r).buffer(r, quad_segs=arc_quad_segs(r))


# Final light smoothing along the vector outline to remove raster noise.
# Merge: images with more parts than this are shaped as a whole (speed).
MAX_SHAPED_PARTS = 60
# Parts smaller than this fraction of the largest are shaped together.
MINOR_PART_FRAC = 0.05
# Fillet where separately shaped parts meet, relative to the rounding radius.
JUNCTION_FILLET = 0.5

# Tracing noise: a binary outline is off by up to half a pixel.
TRACE_NOISE_PX = 0.35


def level_set_smooth(shape: np.ndarray, sigma_px: float, iterations: int = 4) -> np.ndarray:
    """Fill concave waviness at the scale of ``sigma_px``; never remove material.

    Blurring the indicator function and re-thresholding at 0.5 moves an
    outline along its curvature. Taking the union with the input keeps only the
    outward half of that motion: dips and the "scallops" between letters fill
    in, while convex arcs (already rounded to the offset radius by the opening
    step) stay exactly where they are, so the cut never gets closer to the
    artwork than the configured offset.
    """
    from scipy import ndimage

    if sigma_px <= 0:
        return shape
    cur = shape
    for _ in range(iterations):
        field = ndimage.gaussian_filter(cur.astype(np.float32), sigma_px, mode="constant")
        cur = (field >= 0.5) | shape
    return cur


def compute_cutline(mask: Optional[np.ndarray], size_mm: Tuple[float, float], s: CutSettings) -> BaseGeometry:
    """Compute the cut geometry for an image placed at ``size_mm``.

    ``mask`` is the content mask at the image's own pixel resolution (True =
    artwork). Returns polygons in image-local millimetres; empty for ``none``.
    """
    w_mm, h_mm = size_mm
    if s.shape == "none":
        return Polygon()
    if s.shape == "frame" or mask is None or not mask.any():
        return frame_shape(w_mm, h_mm, s.offset_mm, s.corner_radius_mm)

    reach_mm = max(0.0, s.offset_mm) + max(0.0, s.rounding_mm) + (s.merge_mm if s.merge else 0.0) + 1.0
    r = working_resolution(size_mm, mask.shape, reach_mm)
    work = _resample_mask(mask, round(w_mm * r), round(h_mm * r))
    work = _remove_specks(work, s.min_island_mm2 * r * r)
    if not work.any():
        return frame_shape(w_mm, h_mm, s.offset_mm, s.corner_radius_mm)

    pad = int(math.ceil(reach_mm * r)) + 3
    work = np.pad(work, pad)
    origin = (float(pad), float(pad))

    if s.shape in ("convex", "rounded_rect", "circle"):
        base = vectorize(work, r, origin)
        if s.shape == "convex":
            return base.convex_hull.buffer(s.offset_mm, quad_segs=arc_quad_segs(s.offset_mm))
        if s.shape == "circle":
            import shapely

            # centre from shapely's (polygonal) bounding circle, radius exact
            c = shapely.minimum_bounding_circle(base).centroid
            r_mm = float(shapely.minimum_bounding_radius(base)) + s.offset_mm
            return circle(c.x, c.y, max(r_mm, 0.5))
        x0, y0, x1, y1 = base.bounds
        o = s.offset_mm
        return rounded_box(x0 - o, y0 - o, x1 + o, y1 + o, s.corner_radius_mm)

    # --- contour -----------------------------------------------------------
    # Order matters for a clean, curvature-bounded outline:
    #   offset -> merge -> close -> fill waviness (outward only) -> close.
    # The offset makes every convex corner an arc of radius >= offset. The
    # wave fill only adds material, so those arcs stay; the concave junctions
    # it creates are turned into arcs of radius >= rounding by the final close.
    from scipy import ndimage

    base = ndimage.binary_fill_holes(work) if s.fill_holes else work
    if s.merge and s.text_blocks:
        base = enclose_text_lines(base)

    round_px = max(0.0, s.rounding_mm) * r
    smooth_px = max(0.0, s.smooth_mm) * r

    def grow(m: np.ndarray) -> np.ndarray:
        if s.offset_mm >= 0:
            return _dilate(m, s.offset_mm * r)
        g = _erode(m, -s.offset_mm * r)
        return g if g.any() else m

    def shape(m: np.ndarray) -> np.ndarray:
        out = _close(m, round_px)
        if smooth_px > 0:
            out = _close(level_set_smooth(out, smooth_px), round_px)
        return out

    def per_part(src: np.ndarray, fn, minor_frac: float = 0.0) -> np.ndarray:
        """Apply ``fn`` to each connected part of ``src`` on its own (cropped
        with enough margin) and overlay the results. Parts smaller than
        ``minor_frac`` of the largest one (dots, (R) marks) are handled
        together in one pass, which keeps many-part images fast."""
        labels, n = ndimage.label(src, structure=np.ones((3, 3), bool))
        out = np.zeros_like(src)
        reach = int(math.ceil(max(0.0, s.offset_mm) * r + round_px + 3.0 * smooth_px)) + 4
        sizes = np.bincount(labels.ravel(), minlength=n + 1)[1:]
        minor = sizes < minor_frac * sizes.max() if n else np.zeros(0, bool)

        def window(sl):
            return (max(0, sl[0].start - reach), min(src.shape[0], sl[0].stop + reach),
                    max(0, sl[1].start - reach), min(src.shape[1], sl[1].stop + reach))

        jobs = []
        for i, sl in enumerate(ndimage.find_objects(labels), start=1):
            if sl is not None and not minor[i - 1]:
                jobs.append((window(sl), [i]))
        if minor.any():
            ids = (np.flatnonzero(minor) + 1).tolist()
            ys, xs = np.nonzero(np.isin(labels, ids))
            jobs.append((window((slice(ys.min(), ys.max() + 1), slice(xs.min(), xs.max() + 1))), ids))

        def work(job):
            (y0, y1, x0, x1), ids = job
            return job[0], fn(np.isin(labels[y0:y1, x0:x1], ids))

        # parts are independent: spread them over free CPU slots
        for (y0, y1, x0, x1), res in CPU.map(work, jobs):
            out[y0:y1, x0:x1] |= res
        return out

    if not s.merge:
        # Rounding and smoothing must not bridge separate parts: shape each
        # part on its own. Parts whose outlines still overlap become one.
        shaped = per_part(grow(base), shape)
    else:
        n_parts = _n_components(base)
        if n_parts == 1 or n_parts > MAX_SHAPED_PARTS:
            shaped = shape(grow(base))
        else:
            # Each part (e.g. an emblem and a block of text) keeps its own
            # outline; only where they meet is the outline filleted. Shaping
            # the union at once would fill every wedge between the parts.
            shaped = per_part(base, lambda m: shape(grow(m)), minor_frac=MINOR_PART_FRAC)
            if _n_components(shaped) > 1 and s.merge_mm > 0:
                # Organic merge: the smallest closing radius that makes it one piece.
                lo, hi = 0.0, s.merge_mm * r
                if _n_components(_close(shaped, hi)) == 1:
                    for _ in range(6):
                        mid = (lo + hi) / 2.0
                        if _n_components(_close(shaped, mid)) == 1:
                            hi = mid
                        else:
                            lo = mid
                    shaped = _close(shaped, hi)
                # otherwise the bridging step below joins what is left
            shaped = _close(shaped, JUNCTION_FILLET * round_px)
    if s.fill_holes:
        shaped = ndimage.binary_fill_holes(shaped)

    geom = vectorize(shaped, r, origin)
    if s.merge and len(_polygons(geom)) > 1:
        bridge_w = max(3.0, 1.5 * max(s.rounding_mm, 1.0))
        geom = bridge_parts(geom, bridge_w, max(s.rounding_mm, 1.0))
        if s.fill_holes:
            geom = keep_exteriors(geom)

    geom = smooth_geometry(geom, TRACE_NOISE_PX / r)
    if s.fill_holes:
        geom = keep_exteriors(geom)
    return _drop_tiny(geom, 1.0)


# ---------------------------------------------------------------------------
# Text lines
# ---------------------------------------------------------------------------

def find_text_lines(mask: np.ndarray, min_glyphs: int = 3) -> List[np.ndarray]:
    """Find runs of glyph-like parts that form a straight line of text.

    Letters are separate parts of similar height, side by side, sharing a
    baseline, with gaps smaller than their height. Returns one label array
    mask per line (True on the line's parts, including dots and accents that
    sit inside the line's band). Arched or scattered parts are not a line.
    """
    from scipy import ndimage

    labels, n = ndimage.label(mask, structure=np.ones((3, 3), bool))
    if n < min_glyphs:
        return []
    boxes = ndimage.find_objects(labels)
    y0 = np.array([b[0].start for b in boxes], float)
    y1 = np.array([b[0].stop for b in boxes], float)
    x0 = np.array([b[1].start for b in boxes], float)
    x1 = np.array([b[1].stop for b in boxes], float)
    h = y1 - y0
    w = x1 - x0
    big = max(4.0, 0.03 * max(mask.shape))  # ignore specks, dots and accents for now
    cand = [i for i in range(n) if h[i] >= big and w[i] <= 4.0 * h[i]]

    # union-find over neighbouring glyphs
    parent = {i: i for i in cand}

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    order = sorted(cand, key=lambda i: x0[i])
    for ai, i in enumerate(order):
        for j in order[ai + 1:]:
            hmax = max(h[i], h[j])
            if x0[j] - x1[i] > 1.0 * hmax:
                break
            if min(h[i], h[j]) < 0.6 * hmax:  # similar size
                continue
            overlap = min(y1[i], y1[j]) - max(y0[i], y0[j])
            if overlap < 0.75 * min(h[i], h[j]):  # same band
                continue
            parent[find(j)] = find(i)

    groups: dict = {}
    for i in cand:
        groups.setdefault(find(i), []).append(i)

    lines = []
    for members in groups.values():
        if len(members) < min_glyphs:
            continue
        hm = float(np.median(h[members]))
        # most letters sit on one straight baseline (descenders like p, g
        # may hang below it); arched or scattered parts do not
        base_y = float(np.median(y1[members]))
        on_base = np.abs(y1[members] - base_y) <= 0.15 * hm
        if on_base.mean() < 0.7:
            continue
        lx0, lx1 = x0[members].min(), x1[members].max()
        ly0, ly1 = y0[members].min(), y1[members].max()
        if lx1 - lx0 < 2.0 * (ly1 - ly0):
            continue
        sel = set(members)
        # small parts inside the band (i-dots, accents, punctuation) belong to the line
        for k in range(n):
            if k not in sel and x0[k] >= lx0 - 0.2 * hm and x1[k] <= lx1 + 0.2 * hm \
                    and y0[k] >= ly0 - 0.4 * hm and y1[k] <= ly1 + 0.1 * hm and h[k] < big:
                sel.add(k)
        lines.append(np.isin(labels, [k + 1 for k in sel]))
    return lines


def enclose_text_lines(mask: np.ndarray) -> np.ndarray:
    """Fill each detected line of text with its convex hull, so the line gets
    one calm outline (flat along baseline and cap line) instead of following
    every letter."""
    from skimage.morphology import convex_hull_image

    lines = find_text_lines(mask)
    if not lines:
        return mask
    out = mask.copy()
    for line in lines:
        ys, xs = np.nonzero(line)
        ya, yb, xa, xb = ys.min(), ys.max() + 1, xs.min(), xs.max() + 1
        out[ya:yb, xa:xb] |= convex_hull_image(line[ya:yb, xa:xb])
    return out


def _drop_tiny(geom: BaseGeometry, min_area_mm2: float) -> BaseGeometry:
    parts = [p for p in _polygons(geom) if p.area >= min_area_mm2]
    return unary_union(parts) if parts else Polygon()


# ---------------------------------------------------------------------------
# Placement transforms
# ---------------------------------------------------------------------------

def place(geom: BaseGeometry, size_mm: Tuple[float, float], cx: float, cy: float,
          rotation_deg: float, flip: bool = False) -> BaseGeometry:
    """Map image-local geometry onto the sheet.

    The image centre goes to (cx, cy); rotation is clockwise on screen (the
    SVG ``rotate()`` convention in a y-down frame), applied after the
    optional horizontal flip.
    """
    w, h = size_mm
    g = affinity.translate(geom, -w / 2.0, -h / 2.0)
    if flip:
        g = affinity.scale(g, -1.0, 1.0, origin=(0, 0))
    if rotation_deg:
        g = affinity.rotate(g, rotation_deg, origin=(0, 0))
    return affinity.translate(g, cx, cy)


def rings_of(geom: BaseGeometry) -> List[List[Tuple[float, float]]]:
    """All rings (exteriors and holes) as closed coordinate lists."""
    out = []
    for p in _polygons(geom):
        out.append([(float(x), float(y)) for x, y in p.exterior.coords])
        for r in p.interiors:
            out.append([(float(x), float(y)) for x, y in r.coords])
    return out


def to_svg_path(geom: BaseGeometry, precision: int = 3) -> str:
    parts = []
    fmt = f"{{:.{precision}f}}"
    for ring in rings_of(geom):
        if len(ring) < 3:
            continue
        pts = ring[:-1] if ring[0] == ring[-1] else ring
        head = f"M{fmt.format(pts[0][0])} {fmt.format(pts[0][1])}"
        body = "".join(f"L{fmt.format(x)} {fmt.format(y)}" for x, y in pts[1:])
        parts.append(head + body + "Z")
    return "".join(parts)
