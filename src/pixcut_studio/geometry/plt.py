"""Cut-file (PLT) generation, parsing and safety validation.

Coordinate mapping (from the reference implementation, confirmed on hardware):
the cutter frame is the sheet rotated by -90 degrees, 40 units per mm.

    PLT_x = (sheet_height_mm - y_mm) * 40
    PLT_y = x_mm * 40

Command stream: ``IN VER0.1.0 KP<n> U<x>,<y> D<x>,<y> ... U6476,0 @``.
Token emission is delegated to the ported reference encoder so the output stays
byte-compatible with what is known to work.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import List, Optional, Sequence, Tuple

from ..printer.svg_to_plt import _plt_path_commands
from .media import PLT_UNITS_PER_MM, Media

Ring = List[Tuple[float, float]]

PLT_FOOTER = " U6476,0 @ "
_TOKEN_RE = re.compile(r"^(?:IN|VER0\.1\.0|KP(\d{1,3})|([UD])(-?\d{1,6}),(-?\d{1,6})|@)$")


@dataclass
class PerfSettings:
    enabled: bool = False
    kp: int = 53
    dash_mm: float = 8.0
    gap_mm: float = 0.05


def mm_to_plt(ring: Ring, media: Media) -> Ring:
    h = media.height_mm
    return [((h - y) * PLT_UNITS_PER_MM, x * PLT_UNITS_PER_MM) for x, y in ring]


def plt_to_mm(ring: Ring, media: Media) -> Ring:
    h = media.height_mm
    return [(y / PLT_UNITS_PER_MM, h - x / PLT_UNITS_PER_MM) for x, y in ring]


def order_rings(rings: Sequence[Ring], start: Tuple[float, float] = (0.0, 0.0)) -> List[Ring]:
    """Nearest-neighbour ordering to cut down blade-up travel.

    Each closed ring is also rotated to start at the vertex closest to the
    current blade position.
    """
    remaining = [list(r) for r in rings if len(r) >= 2]
    out: List[Ring] = []
    pos = start
    while remaining:
        best_i, best_j, best_d = 0, 0, math.inf
        for i, r in enumerate(remaining):
            closed = r[0] == r[-1]
            cand = range(len(r) - 1) if closed else (0,)
            for j in cand:
                d = (r[j][0] - pos[0]) ** 2 + (r[j][1] - pos[1]) ** 2
                if d < best_d:
                    best_i, best_j, best_d = i, j, d
        r = remaining.pop(best_i)
        if r[0] == r[-1] and best_j:
            core = r[:-1]
            core = core[best_j:] + core[:best_j]
            r = core + [core[0]]
        out.append(r)
        pos = r[-1]
    return out


def _holes_first(rings: Sequence[Ring], is_hole: Sequence[bool]) -> List[Ring]:
    out = order_rings([r for r, h in zip(rings, is_hole) if h])
    start = out[-1][-1] if out else (0.0, 0.0)
    return out + order_rings([r for r, h in zip(rings, is_hole) if not h], start)


def encode_plt(shells_mm: Sequence[Ring], holes_mm: Sequence[Ring], media: Media, kp: int,
               perf: Optional[PerfSettings] = None) -> str:
    """Encode sheet-mm rings into the PixCut PLT dialect.

    Holes are cut before outlines so a sticker is still held by the sheet
    while its inner cuts are made.
    """
    rings = list(holes_mm) + list(shells_mm)
    flags = [True] * len(holes_mm) + [False] * len(shells_mm)
    ordered = _holes_first([mm_to_plt(r, media) for r in rings], flags)
    if perf and perf.enabled:
        upm = PLT_UNITS_PER_MM
        parts = ["IN", "VER0.1.0"]
        parts += _plt_path_commands(
            ordered,
            perf.dash_mm * upm,
            perf.gap_mm * upm,
            dash_kp=int(perf.kp),
            gap_kp=int(kp),
            nudge_u=0.2 * upm,
        )
    else:
        parts = ["IN", "VER0.1.0", f"KP{int(kp)}"]
        parts += _plt_path_commands(ordered)
    parts.append(PLT_FOOTER)
    return " ".join(parts)


@dataclass
class PltReport:
    ok: bool
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    paths: int = 0
    points: int = 0
    cut_length_mm: float = 0.0
    kp_values: List[int] = field(default_factory=list)
    polylines_mm: List[Ring] = field(default_factory=list)  # blade-down strokes, for previews

    def to_dict(self, with_polylines: bool = False) -> dict:
        d = {
            "ok": self.ok,
            "errors": self.errors,
            "warnings": self.warnings,
            "paths": self.paths,
            "points": self.points,
            "cut_length_mm": round(self.cut_length_mm, 1),
            "kp_values": self.kp_values,
        }
        if with_polylines:
            d["polylines_mm"] = [[(round(x, 3), round(y, 3)) for x, y in p] for p in self.polylines_mm]
        return d


@dataclass
class PltLimits:
    kp_min: int = 1
    kp_max: int = 60
    edge_margin_mm: float = 1.0  # minimum distance of any blade-down point from the sheet edge
    max_points: int = 200_000
    max_cut_length_mm: float = 60_000.0
    max_paths: int = 2_000


def validate_plt(text: str, media: Media, limits: PltLimits) -> PltReport:
    """Strictly parse a PLT stream and check it against hardware-safety limits.

    This runs on the bytes that will be sent to the cutter, independent of how
    they were produced, so it also catches bugs in the generator.
    """
    rep = PltReport(ok=True)
    if not media.can_cut:
        rep.errors.append(f"media {media.key} does not support cutting")
    if not text.endswith(PLT_FOOTER):
        rep.errors.append("cut file does not end with the expected footer")
    tokens = text.split()
    if tokens[:2] != ["IN", "VER0.1.0"]:
        rep.errors.append("cut file does not start with the expected header")
    max_x = media.height_mm * PLT_UNITS_PER_MM
    max_y = media.width_mm * PLT_UNITS_PER_MM
    m = limits.edge_margin_mm * PLT_UNITS_PER_MM
    kps = set()
    cur: Optional[Ring] = None
    pos: Optional[Tuple[float, float]] = None
    out_of_bounds = 0
    footer_seen = False
    for i, tok in enumerate(tokens):
        mt = _TOKEN_RE.match(tok)
        if not mt:
            rep.errors.append(f"unexpected token {tok[:20]!r} at position {i}")
            if len(rep.errors) > 20:
                break
            continue
        if tok == "@":
            footer_seen = True
            continue
        if footer_seen:
            rep.errors.append("commands after end-of-file marker")
            break
        if mt.group(1):
            kp = int(mt.group(1))
            kps.add(kp)
            if not limits.kp_min <= kp <= limits.kp_max:
                rep.errors.append(f"knife pressure KP{kp} outside allowed {limits.kp_min}..{limits.kp_max}")
            continue
        if mt.group(2):
            x, y = int(mt.group(3)), int(mt.group(4))
            is_footer_move = i == len(tokens) - 2 and tok == "U6476,0"
            if mt.group(2) == "U":
                if cur and len(cur) > 1:
                    rep.polylines_mm.append(plt_to_mm(cur, media))
                cur = None
                if not is_footer_move and not (0 <= x <= max_x and 0 <= y <= max_y):
                    out_of_bounds += 1
                pos = (x, y)
            else:
                if not (m <= x <= max_x - m and m <= y <= max_y - m):
                    out_of_bounds += 1
                if cur is None:
                    cur = [pos] if pos is not None else []
                    rep.paths += 1
                if pos is not None and cur:
                    rep.cut_length_mm += math.hypot(x - pos[0], y - pos[1]) / PLT_UNITS_PER_MM
                cur.append((x, y))
                pos = (x, y)
            rep.points += 1
    if cur and len(cur) > 1:
        rep.polylines_mm.append(plt_to_mm(cur, media))
    rep.kp_values = sorted(kps)
    if not kps and rep.points:
        rep.errors.append("no knife pressure set")
    if out_of_bounds:
        rep.errors.append(
            f"{out_of_bounds} cut points are outside the sheet or within {limits.edge_margin_mm} mm of its edge"
        )
    if rep.points > limits.max_points:
        rep.errors.append(f"too many points ({rep.points} > {limits.max_points})")
    if rep.paths > limits.max_paths:
        rep.errors.append(f"too many cut paths ({rep.paths} > {limits.max_paths})")
    if rep.cut_length_mm > limits.max_cut_length_mm:
        rep.errors.append(f"total cut length {rep.cut_length_mm:.0f} mm exceeds {limits.max_cut_length_mm:.0f} mm")
    if rep.paths == 0:
        rep.warnings.append("nothing to cut")
    rep.ok = not rep.errors
    return rep
