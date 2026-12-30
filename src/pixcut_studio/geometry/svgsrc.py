"""SVG assets: rendering for print and loading embedded cutlines.

An SVG can carry its own cutline. Elements count as cut geometry when they, or
any ancestor group, are marked by one of these conventions:

* an ``id``, ``class``, ``inkscape:label`` or ``serif:id`` containing
  ``cut``, ``outline`` or ``contour`` (e.g. an Inkscape layer named "Cut")
* a stroke in the spot colour ``#ff00ff`` (magenta, the common "CutContour"
  convention) or the perf-cut colour ``#ff8800``

Cut elements are removed before rendering the artwork, so they are never printed.
"""
from __future__ import annotations

import io
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import List, Optional, Tuple

from PIL import Image
from shapely.geometry import Polygon
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

CUT_NAME_RE = re.compile(r"cut|outline|contour", re.IGNORECASE)
CUT_STROKES = {"ff00ff"}
PERF_STROKES = {"ff8800"}
_MARK = "data-pixcut-cut"
_LABEL_ATTRS = (
    "id",
    "class",
    "{http://www.inkscape.org/namespaces/inkscape}label",
    "{http://www.serif.com/}id",
)
_SHAPE_TAGS = {"path", "rect", "circle", "ellipse", "line", "polyline", "polygon"}
# Max distance between the ends of a path for it to count as closed.
CLOSE_TOLERANCE_REL = 0.01
MAX_SVG_BYTES = 20 * 1024 * 1024


@dataclass
class SvgInfo:
    width_px: float  # document size in CSS px (96/in)
    height_px: float
    physical: bool  # width/height given in physical units
    has_cut: bool

    @property
    def width_mm(self) -> float:
        return self.width_px * 25.4 / 96.0

    @property
    def height_mm(self) -> float:
        return self.height_px * 25.4 / 96.0


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _stroke_hex(el: ET.Element) -> Optional[str]:
    stroke = el.get("stroke")
    style = el.get("style") or ""
    m = re.search(r"(?:^|;)\s*stroke\s*:\s*([^;]+)", style)
    if m:
        stroke = m.group(1).strip()
    if not stroke:
        return None
    s = stroke.strip().lower().lstrip("#")
    if len(s) == 3 and all(c in "0123456789abcdef" for c in s):
        s = "".join(c * 2 for c in s)
    named = {"magenta": "ff00ff", "fuchsia": "ff00ff"}
    return named.get(s, s if len(s) == 6 else None)


def _is_marked(el: ET.Element) -> bool:
    for attr in _LABEL_ATTRS:
        v = el.get(attr)
        if v and CUT_NAME_RE.search(v):
            return True
    return False


def mark_cut_elements(root: ET.Element) -> Tuple[int, int]:
    """Tag cut shapes with ``data-pixcut-cut`` ("kiss" or "perf").

    Returns (kiss_count, perf_count).
    """
    counts = [0, 0]

    def walk(el: ET.Element, inherited: bool) -> None:
        marked = inherited or _is_marked(el)
        if _local(el.tag) in _SHAPE_TAGS:
            colour = _stroke_hex(el)
            if colour in PERF_STROKES:
                el.set(_MARK, "perf")
                counts[1] += 1
            elif marked or colour in CUT_STROKES:
                el.set(_MARK, "kiss")
                counts[0] += 1
        for child in list(el):
            walk(child, marked)

    walk(root, False)
    return counts[0], counts[1]


def _parse(data: bytes) -> ET.Element:
    if len(data) > MAX_SVG_BYTES:
        raise ValueError("SVG too large")
    # Refuse DTD/entity tricks (billion laughs, external entities).
    head = data[:4096].lower()
    if b"<!entity" in head:
        raise ValueError("SVG entity declarations are not allowed")
    ET.register_namespace("", "http://www.w3.org/2000/svg")
    ET.register_namespace("xlink", "http://www.w3.org/1999/xlink")
    ET.register_namespace("inkscape", "http://www.inkscape.org/namespaces/inkscape")
    ET.register_namespace("sodipodi", "http://sodipodi.sourceforge.net/DTD/sodipodi-0.dtd")
    return ET.fromstring(data)


def _strip_cut(root: ET.Element) -> None:
    def walk(el: ET.Element) -> None:
        for child in list(el):
            if child.get(_MARK):
                el.remove(child)
            else:
                walk(child)

    walk(root)


def _strip_external_refs(root: ET.Element) -> None:
    """Drop references to files/URLs so rendering cannot read the filesystem."""
    href_attrs = ("href", "{http://www.w3.org/1999/xlink}href")
    for el in root.iter():
        for a in href_attrs:
            v = el.get(a)
            if v is not None and not v.startswith(("#", "data:")):
                del el.attrib[a]


def svg_info(data: bytes) -> SvgInfo:
    from svgelements import SVG

    root = _parse(data)
    kiss, perf = mark_cut_elements(root)
    w_attr = (root.get("width") or "").strip()
    physical = bool(re.search(r"(mm|cm|in|pt|pc)$", w_attr))
    svg = SVG.parse(io.BytesIO(data), ppi=96.0)
    w, h = float(svg.width or 0), float(svg.height or 0)
    if w <= 0 or h <= 0:
        raise ValueError("SVG has no usable size (set width/height or viewBox)")
    return SvgInfo(w, h, physical, kiss + perf > 0)


def render_svg(data: bytes, width_px: int, include_cut: bool = False) -> Image.Image:
    """Render the artwork (cut layer removed) to an RGBA image."""
    import resvg_py

    root = _parse(data)
    mark_cut_elements(root)
    if not include_cut:
        _strip_cut(root)
    _strip_external_refs(root)
    for el in root.iter():
        el.attrib.pop(_MARK, None)
    svg_text = ET.tostring(root, encoding="unicode")
    # dpi must be explicit: resvg_py defaults to 0, which makes mm/in sizes zero
    png = resvg_py.svg_to_bytes(svg_string=svg_text, width=int(width_px), dpi=96.0)
    return Image.open(io.BytesIO(bytes(png))).convert("RGBA")


def _flatten(shape, tolerance: float) -> List[List[Tuple[float, float]]]:
    """Flatten an svgelements shape into polylines (one per subpath)."""
    from svgelements import Close, Move, Path as SvgPath

    path = abs(SvgPath(shape))  # reify transforms
    polys: List[List[Tuple[float, float]]] = []
    cur: List[Tuple[float, float]] = []
    for seg in path:
        if isinstance(seg, Move):
            if len(cur) > 1:
                polys.append(cur)
            cur = [(seg.end.x, seg.end.y)]
            continue
        if isinstance(seg, Close):
            if cur:
                cur.append(cur[0])
                polys.append(cur)
            cur = []
            continue
        length = seg.length(error=1e-3) if hasattr(seg, "length") else 0.0
        steps = max(1, int(length / tolerance)) if type(seg).__name__ != "Line" else 1
        if not cur and seg.start is not None:
            cur = [(seg.start.x, seg.start.y)]
        for i in range(1, steps + 1):
            p = seg.point(i / steps)
            cur.append((p.x, p.y))
    if len(cur) > 1:
        polys.append(cur)
    return polys


@dataclass
class SvgCut:
    kiss: BaseGeometry  # closed shapes, in document px
    perf: BaseGeometry
    open_paths: int  # paths dropped because they were not closed


def svg_cut_geometry(data: bytes) -> SvgCut:
    """Extract the marked cut geometry in document px units."""
    from svgelements import SVG, Shape

    root = _parse(data)
    kiss_n, perf_n = mark_cut_elements(root)
    if kiss_n + perf_n == 0:
        return SvgCut(Polygon(), Polygon(), 0)
    marked = ET.tostring(root, encoding="unicode")
    svg = SVG.parse(io.StringIO(marked), ppi=96.0)
    diag = (float(svg.width) ** 2 + float(svg.height) ** 2) ** 0.5
    tol = max(diag / 4000.0, 0.05)
    kiss, perf = [], []
    dropped = 0
    for el in svg.elements():
        if not isinstance(el, Shape):
            continue
        kind = el.values.get(_MARK)
        if not kind:
            continue
        for poly in _flatten(el, tol):
            if len(poly) < 3:
                continue
            (x0, y0), (x1, y1) = poly[0], poly[-1]
            if ((x1 - x0) ** 2 + (y1 - y0) ** 2) ** 0.5 > diag * CLOSE_TOLERANCE_REL:
                dropped += 1
                continue
            p = Polygon(poly)
            if not p.is_valid:
                p = p.buffer(0)
            if p.is_empty:
                continue
            (perf if kind == "perf" else kiss).append(p)
    # Nested closed shapes are separate cuts in a die line; even-odd keeps them.
    return SvgCut(_even_odd_union(kiss), _even_odd_union(perf), dropped)


def _even_odd_union(polys: List[Polygon]) -> BaseGeometry:
    if not polys:
        return Polygon()
    out = polys[0]
    for p in polys[1:]:
        out = out.symmetric_difference(p)
    return unary_union([out])

