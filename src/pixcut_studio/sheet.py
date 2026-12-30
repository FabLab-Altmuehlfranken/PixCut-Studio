"""Sheet composition: placed cutlines, layout checks, print raster and cut file."""
from __future__ import annotations

import io
from dataclasses import dataclass
from typing import Container, Dict, List, Optional, Protocol, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageOps
from shapely.geometry import box
from shapely.geometry.base import BaseGeometry
from shapely.strtree import STRtree

from .geometry.cutline import THIN_BORDER_MM, CutSettings, _polygons, place
from .geometry.media import MM_PER_IN, PRINT_DPI, Media, get_media
from .geometry.plt import PerfSettings, PltLimits, PltReport, encode_plt, validate_plt
from .model import Issue, Placement, Sheet

# Cutlines closer than this are flagged: the blade would tear the gap.
MIN_CUT_GAP_MM = 0.8


class AssetProvider(Protocol):
    def exists(self, asset_id: str) -> bool: ...
    def aspect(self, asset_id: str) -> float: ...  # height / width
    def cutline(self, asset_id: str, width_mm: float) -> BaseGeometry: ...
    def cut_settings(self, asset_id: str) -> CutSettings: ...
    def cut_settings_at(self, asset_id: str, width_mm: float) -> CutSettings: ...  # scaled to the size
    def print_image(self, asset_id: str, width_px: int, height_px: int) -> Image.Image: ...


@dataclass
class PlacedCut:
    placement: Placement
    size_mm: Tuple[float, float]
    local: BaseGeometry
    geom: BaseGeometry  # on the sheet


def placement_size(p: Placement, prov: AssetProvider) -> Tuple[float, float]:
    return (p.width, p.width * prov.aspect(p.asset_id))


def placed_cuts(sheet: Sheet, prov: AssetProvider) -> List[PlacedCut]:
    out = []
    for p in sheet.placements:
        if not prov.exists(p.asset_id):
            continue
        size = placement_size(p, prov)
        local = prov.cutline(p.asset_id, p.width)
        out.append(PlacedCut(p, size, local, place(local, size, p.x, p.y, p.rotation, p.flip)))
    return out


def image_footprint(p: Placement, size: Tuple[float, float]) -> BaseGeometry:
    return place(box(0, 0, size[0], size[1]), size, p.x, p.y, p.rotation, p.flip)


def check_sheet(sheet: Sheet, prov: AssetProvider, edge_margin_mm: float,
                cuts: Optional[List[PlacedCut]] = None, materials: Optional[Container[str]] = None) -> List[Issue]:
    """``materials``: ids of the materials that exist (None: do not check)."""
    media = get_media(sheet.media)
    issues: List[Issue] = []
    if media.can_cut and materials is not None and sheet.material not in materials:
        issues.append(Issue(level="error", code="unknown_material",
                            message="This sheet's material no longer exists. Choose another one in the sheet settings."))
    missing = [p.id for p in sheet.placements if not prov.exists(p.asset_id)]
    if missing:
        issues.append(Issue(level="error", code="missing_asset",
                            message="Some stickers refer to images that were deleted.", placements=missing))
    cuts = placed_cuts(sheet, prov) if cuts is None else cuts
    sheet_box = box(0, 0, media.width_mm, media.height_mm)
    safe = box(edge_margin_mm, edge_margin_mm, media.width_mm - edge_margin_mm, media.height_mm - edge_margin_mm)

    outside, off_sheet = [], []
    for c in cuts:
        if c.geom.is_empty:
            fp = image_footprint(c.placement, c.size_mm)
            if not fp.intersects(sheet_box):
                off_sheet.append(c.placement.id)
            continue
        if not media.can_cut:
            continue
        if not safe.contains(c.geom):
            outside.append(c.placement.id)
    if outside:
        issues.append(Issue(level="error", code="out_of_bounds",
                            message=f"Cutlines must stay at least {edge_margin_mm:g} mm inside the sheet edge.",
                            placements=outside))
    if off_sheet:
        issues.append(Issue(level="warning", code="off_sheet",
                            message="Some images are completely outside the sheet.", placements=off_sheet))

    mw, mh = sheet.sticker_max_width_mm, sheet.sticker_max_height_mm
    if mw or mh:
        too_big = []
        for p in sheet.placements:
            if not prov.exists(p.asset_id):
                continue
            w, h = placement_size(p, prov)
            if (mw and w > mw + 0.05) or (mh and h > mh + 0.05):
                too_big.append(p.id)
        if too_big:
            limit = " × ".join(f"{v:g} mm" for v in (mw, mh) if v)
            what = "width × height" if mw and mh else ("width" if mw else "height")
            issues.append(Issue(level="warning", code="too_large",
                                message=f"Some stickers are larger than this sheet's sticker size ({what} {limit}).",
                                placements=too_big))

    if media.can_cut:
        thin = []
        for c in cuts:
            if c.geom.is_empty or not prov.exists(c.placement.asset_id):
                continue
            cs = prov.cut_settings_at(c.placement.asset_id, c.placement.width)
            if cs.shape != "none" and 0 <= cs.offset_mm < THIN_BORDER_MM:
                thin.append(c.placement.id)
        if thin:
            issues.append(Issue(level="warning", code="thin_border",
                                message=f"Some stickers are so small that their border is under {THIN_BORDER_MM:g} mm; "
                                        "the cut may touch the artwork.", placements=thin))

    if media.can_cut:
        active = [c for c in cuts if not c.geom.is_empty]
        if active:
            tree = STRtree([c.geom for c in active])
            overlap, close = set(), set()
            for i, c in enumerate(active):
                for j in tree.query(c.geom, predicate="dwithin", distance=MIN_CUT_GAP_MM):
                    j = int(j)
                    if j <= i:
                        continue
                    pair = (c.placement.id, active[j].placement.id)
                    if c.geom.intersects(active[j].geom):
                        overlap.update(pair)
                    else:
                        close.update(pair)
            if overlap:
                issues.append(Issue(level="warning", code="overlap",
                                    message="Some cutlines overlap: those stickers will be cut into each other.",
                                    placements=sorted(overlap)))
            if close:
                issues.append(Issue(level="warning", code="too_close",
                                    message=f"Some cutlines are closer than {MIN_CUT_GAP_MM:g} mm; the gap may tear.",
                                    placements=sorted(close)))
    else:
        if any(not c.geom.is_empty for c in cuts):
            issues.append(Issue(level="warning", code="no_cut_media",
                                message=f"{media.label} cannot be cut; only the print will be produced."))
    if not sheet.placements:
        issues.append(Issue(level="error", code="empty", message="The sheet is empty."))
    return issues


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

def _hex_rgba(colour: str) -> Tuple[int, int, int, int]:
    c = colour.lstrip("#")
    if len(c) == 3:
        c = "".join(ch * 2 for ch in c)
    return (int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16), 255)


def _draw_geom(draw: ImageDraw.ImageDraw, geom: BaseGeometry, scale: float, fill) -> None:
    for poly in _polygons(geom):
        draw.polygon([(x * scale, y * scale) for x, y in poly.exterior.coords], fill=fill)
        for hole in poly.interiors:
            draw.polygon([(x * scale, y * scale) for x, y in hole.coords], fill=0 if fill == 255 else (0, 0, 0, 0))


def render_sheet(sheet: Sheet, prov: AssetProvider, dpi: int = PRINT_DPI, bleed_mm: float = 1.0,
                 cuts: Optional[List[PlacedCut]] = None, draw_cutlines: bool = False) -> Image.Image:
    """Composite the print raster (RGB, logical sheet size at ``dpi``).

    Each sticker's artwork is clipped to its cutline grown by ``bleed_mm``, so
    artwork never prints onto a neighbouring sticker.
    """
    media = get_media(sheet.media)
    scale = dpi / MM_PER_IN  # px per mm
    size = (round(media.width_mm * scale), round(media.height_mm * scale))
    bg = _hex_rgba(sheet.background) if sheet.background else (255, 255, 255, 255)
    canvas = Image.new("RGBA", size, bg)
    cuts = placed_cuts(sheet, prov) if cuts is None else cuts
    for c in cuts:
        p = c.placement
        w_mm, h_mm = c.size_mm
        w_px, h_px = max(1, round(w_mm * scale)), max(1, round(h_mm * scale))
        settings = prov.cut_settings(p.asset_id)
        clip_cut = media.can_cut and not c.geom.is_empty

        if clip_cut and settings.border_color:
            border = Image.new("RGBA", size, (0, 0, 0, 0))
            _draw_geom(ImageDraw.Draw(border), c.geom, scale, _hex_rgba(settings.border_color))
            canvas = Image.alpha_composite(canvas, border)

        art = prov.print_image(p.asset_id, w_px, h_px)
        if p.flip:
            art = ImageOps.mirror(art)
        if p.rotation:
            art = art.rotate(-p.rotation, resample=Image.BICUBIC, expand=True)
        layer = Image.new("RGBA", size, (0, 0, 0, 0))
        ox = round(p.x * scale - art.width / 2.0)
        oy = round(p.y * scale - art.height / 2.0)
        layer.paste(art, (ox, oy))
        if clip_cut:
            clip = Image.new("L", size, 0)
            _draw_geom(ImageDraw.Draw(clip), c.geom.buffer(bleed_mm, quad_segs=8), scale, 255)
            alpha = np.minimum(np.asarray(layer.getchannel("A")), np.asarray(clip))
            layer.putalpha(Image.fromarray(alpha))
        canvas = Image.alpha_composite(canvas, layer)

    if draw_cutlines:
        d = ImageDraw.Draw(canvas)
        for c in cuts:
            for poly in _polygons(c.geom):
                for ring in [poly.exterior, *poly.interiors]:
                    d.line([(x * scale, y * scale) for x, y in ring.coords], fill=(230, 0, 60, 255),
                           width=max(1, round(scale * 0.25)))
    return canvas.convert("RGB")


# ---------------------------------------------------------------------------
# Cut file
# ---------------------------------------------------------------------------

def cut_rings(cuts: List[PlacedCut]) -> Tuple[List[list], List[list]]:
    shells, holes = [], []
    for c in cuts:
        for poly in _polygons(c.geom):
            shells.append([(float(x), float(y)) for x, y in poly.exterior.coords])
            for r in poly.interiors:
                holes.append([(float(x), float(y)) for x, y in r.coords])
    return shells, holes


@dataclass
class PrintArtifacts:
    jpeg: bytes  # logical-size JPEG; the orchestrator adds registration padding
    jpeg_quality: int
    plt: Optional[str]  # None for print-only media
    plt_report: Optional[PltReport]
    issues: List[Issue]
    preview_png: bytes  # sheet with cutlines drawn, for the approval screen

    @property
    def ok(self) -> bool:
        if any(i.level == "error" for i in self.issues):
            return False
        return self.plt_report is None or self.plt_report.ok


def build_artifacts(sheet: Sheet, prov: AssetProvider, *, kp: int, perf: Optional[PerfSettings],
                    limits: PltLimits, edge_margin_mm: float, bleed_mm: float = 1.0,
                    materials: Optional[Container[str]] = None) -> PrintArtifacts:
    from .printer.jpeg import encode_print_jpeg

    media = get_media(sheet.media)
    cuts = placed_cuts(sheet, prov)
    issues = check_sheet(sheet, prov, edge_margin_mm, cuts, materials)
    raster = render_sheet(sheet, prov, cuts=cuts, bleed_mm=bleed_mm)
    jpeg, quality = encode_print_jpeg(raster)

    plt_text: Optional[str] = None
    report: Optional[PltReport] = None
    if media.can_cut:
        shells, holes = cut_rings(cuts)
        plt_text = encode_plt(shells, holes, media, kp, perf)
        report = validate_plt(plt_text, media, limits)

    preview = _preview_from_plt(raster, report, media)
    buf = io.BytesIO()
    preview.save(buf, format="PNG", optimize=False)
    return PrintArtifacts(jpeg, quality, plt_text, report, issues, buf.getvalue())


def _preview_from_plt(raster: Image.Image, report: Optional[PltReport], media: Media) -> Image.Image:
    """Approval preview: the cutlines are drawn from the *parsed cut file*, not
    from the layout model, so staff see what the blade will actually do."""
    img = raster.copy()
    if report is None:
        return img
    scale = img.width / media.width_mm
    d = ImageDraw.Draw(img)
    for line in report.polylines_mm:
        d.line([(x * scale, y * scale) for x, y in line], fill=(230, 0, 60), width=3)
    return img


def sheet_raster_size(media_key: str, dpi: int = PRINT_DPI) -> Tuple[int, int]:
    m = get_media(media_key)
    s = dpi / MM_PER_IN
    return (round(m.width_mm * s), round(m.height_mm * s))


def asset_ids(sheet: Sheet) -> Dict[str, int]:
    out: Dict[str, int] = {}
    for p in sheet.placements:
        out[p.asset_id] = out.get(p.asset_id, 0) + 1
    return out

