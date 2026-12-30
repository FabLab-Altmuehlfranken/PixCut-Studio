"""Auto-arrange and fill-sheet operations on a Sheet."""
from __future__ import annotations

import uuid
from typing import List, Literal, Optional, Sequence

from shapely.geometry import box

from .geometry.cutline import place
from .geometry.media import get_media
from .geometry.nest import Nester, NestItem
from .model import Placement, Sheet
from .sheet import AssetProvider, image_footprint, placement_size


def _local_outline(p: Placement, prov: AssetProvider):
    """Cut outline (or image frame when not cut) centred on the image centre,
    flip applied, rotation not applied."""
    size = placement_size(p, prov)
    geom = prov.cutline(p.asset_id, p.width)
    if geom.is_empty:
        geom = box(0, 0, size[0], size[1])
    return place(geom, size, 0.0, 0.0, 0.0, p.flip)


def _placed_outline(p: Placement, prov: AssetProvider):
    size = placement_size(p, prov)
    geom = prov.cutline(p.asset_id, p.width)
    if geom.is_empty:
        return image_footprint(p, size)
    return place(geom, size, p.x, p.y, p.rotation, p.flip)


def arrange(sheet: Sheet, prov: AssetProvider, *, mode: Literal["arrange", "fill"] = "arrange",
            selection: Optional[Sequence[str]] = None, rotations: str = "90", edge_mm: float = 2.5,
            spacing_mm: Optional[float] = None, time_budget_s: float = 4.0, max_new: int = 300) -> dict:
    """Return ``{"sheet": Sheet, "placed": n, "unplaced": [ids], "added": n}``.

    arrange: re-pack the selected (default: all unlocked) stickers around the
             locked/unselected ones.
    fill:    add copies of the selected stickers (default: every distinct
             sticker on the sheet) into the free space, round-robin.
    """
    media = get_media(sheet.media)
    spacing = sheet.spacing_mm if spacing_mm is None else spacing_mm
    placements = [p for p in sheet.placements if prov.exists(p.asset_id)]
    sel = set(selection or [])
    nester = Nester(media.width_mm, media.height_mm, edge_mm=edge_mm, spacing_mm=spacing, rotations=rotations)

    if mode == "arrange":
        movable = [p for p in placements if not p.locked and (not sel or p.id in sel)]
        fixed = [p for p in placements if p not in movable]
        items = [
            NestItem(key=p.id, shape_key=f"{p.asset_id}:{p.width:.1f}:{int(p.flip)}", geom=_local_outline(p, prov),
                     rotation=p.rotation)
            for p in movable
        ]
        res = nester.run(items, fixed=[_placed_outline(p, prov) for p in fixed], time_budget_s=time_budget_s)
        by_id = {p.id: p for p in movable}
        for key, (cx, cy, rot) in res.placed.items():
            p = by_id[key]
            p.x, p.y, p.rotation = round(cx, 3), round(cy, 3), rot
        # stickers that did not fit are parked below the sheet so they stay visible
        y = media.height_mm + 10
        for key in res.unplaced:
            p = by_id[key]
            size = placement_size(p, prov)
            p.x, p.y = media.width_mm / 2, y + size[1] / 2
            y += size[1] + 5
        return {"sheet": sheet, "placed": len(res.placed), "unplaced": list(res.unplaced), "added": 0}

    # fill
    templates: List[Placement] = []
    seen = set()
    for p in placements:
        if sel and p.id not in sel:
            continue
        k = (p.asset_id, round(p.width, 1), p.flip)
        if k not in seen:
            seen.add(k)
            templates.append(p)
    if not templates:
        return {"sheet": sheet, "placed": 0, "unplaced": [], "added": 0}
    items = [
        NestItem(key=str(i), shape_key=f"{t.asset_id}:{t.width:.1f}:{int(t.flip)}", geom=_local_outline(t, prov),
                 rotation=t.rotation)
        for i, t in enumerate(templates)
    ]
    res = nester.run(items, fixed=[_placed_outline(p, prov) for p in placements], time_budget_s=time_budget_s, fill=True)
    added = 0
    for key, (cx, cy, rot) in list(res.placed.items())[:max_new]:
        t = templates[int(key.split("#")[0])]
        sheet.placements.append(Placement(id=uuid.uuid4().hex[:12], asset_id=t.asset_id, x=round(cx, 3), y=round(cy, 3),
                                          width=t.width, rotation=rot, flip=t.flip))
        added += 1
    return {"sheet": sheet, "placed": added, "unplaced": [], "added": added}
