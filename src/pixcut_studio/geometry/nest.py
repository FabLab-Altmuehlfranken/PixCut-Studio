"""Automatic sticker arrangement (irregular-shape nesting).

Shapes are rasterised *conservatively* onto a grid: a cell is marked when any
part of the shape could touch it. Collisions are therefore impossible in the
real geometry, at the cost of under one cell of extra gap. For every candidate
rotation, one FFT correlation gives the overlap count at *every* position at
once. Items are placed greedily at the best free position, with several orderings
tried within a time budget; the best result wins (most stickers placed, then the
most compact).
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np
import shapely
from scipy import fft as sfft
from shapely import affinity
from shapely.geometry.base import BaseGeometry

from ..cpu import CPU

ROTATION_SETS = {
    "none": (0.0,),
    "90": (0.0, 90.0, 180.0, 270.0),
    "free": tuple(float(a) for a in range(0, 360, 15)),
}


@dataclass
class NestItem:
    key: str  # identifies the item in the result
    shape_key: str  # items with equal shape_key share rasterisations
    geom: BaseGeometry  # outline centred on the item's reference point (image centre)
    rotation: float = 0.0  # current rotation; used when rotations are not allowed
    allow_rotate: bool = True


@dataclass
class NestResult:
    placed: Dict[str, Tuple[float, float, float]] = field(default_factory=dict)  # key -> (cx, cy, rot)
    unplaced: List[str] = field(default_factory=list)
    used_height_mm: float = 0.0
    attempts: int = 0


@dataclass
class _Kernel:
    mask: np.ndarray
    fft: Optional[np.ndarray]
    minx: float
    miny: float
    rotation: float


class _Grid:
    def __init__(self, width_mm: float, height_mm: float, edge_mm: float, spacing_mm: float, res: float):
        self.res = res
        self.ox = edge_mm - spacing_mm / 2.0  # grid origin on the sheet (mm)
        self.oy = edge_mm - spacing_mm / 2.0
        self.w = int(math.floor((width_mm - 2 * self.ox) * res))
        self.h = int(math.floor((height_mm - 2 * self.oy) * res))
        self.occ = np.zeros((self.h, self.w), np.float32)


def _raster(geom: BaseGeometry, res: float, pad_mm: float) -> Tuple[np.ndarray, float, float]:
    """Mark every cell the (buffered) shape could touch."""
    cell = 1.0 / res
    g = geom.buffer(pad_mm + cell * 0.7072, quad_segs=8)  # + half a cell diagonal
    minx, miny, maxx, maxy = g.bounds
    w = max(1, int(math.ceil((maxx - minx) * res)))
    h = max(1, int(math.ceil((maxy - miny) * res)))
    xs = minx + (np.arange(w) + 0.5) * cell
    ys = miny + (np.arange(h) + 0.5) * cell
    xx, yy = np.meshgrid(xs, ys)
    shapely.prepare(g)
    mask = shapely.contains_xy(g, xx, yy)
    return mask, minx, miny


class Nester:
    def __init__(self, width_mm: float, height_mm: float, *, edge_mm: float, spacing_mm: float,
                 res: float = 3.0, rotations: str = "90", gravity: str = "top"):
        self.width_mm = width_mm
        self.height_mm = height_mm
        self.edge_mm = edge_mm
        self.spacing_mm = spacing_mm
        self.res = res
        self.rotations = ROTATION_SETS[rotations]
        self.gravity = gravity
        self._kernels: Dict[Tuple[str, float], _Kernel] = {}
        self._fft_shape: Optional[Tuple[int, int]] = None

    # -- kernels -------------------------------------------------------------
    def _kernel(self, item: NestItem, rot: float) -> _Kernel:
        k = (item.shape_key, round(rot % 360.0, 3))
        if k not in self._kernels:
            g = affinity.rotate(item.geom, rot, origin=(0, 0)) if rot else item.geom
            mask, minx, miny = _raster(g, self.res, self.spacing_mm / 2.0)
            self._kernels[k] = _Kernel(mask, None, minx, miny, rot)
        return self._kernels[k]

    def _candidate_rotations(self, item: NestItem) -> Sequence[float]:
        if not item.allow_rotate or len(self.rotations) == 1:
            return (item.rotation,)
        return self.rotations

    # -- obstacles -----------------------------------------------------------
    def _mark(self, grid: _Grid, geom: BaseGeometry) -> None:
        """Mark grid cells an obstacle (plus half the spacing) could touch."""
        cell = 1.0 / self.res
        g = geom.buffer(self.spacing_mm / 2.0 + cell * 0.7072, quad_segs=8)
        minx, miny, maxx, maxy = g.bounds
        j0 = max(0, int(math.floor((minx - grid.ox) * self.res)))
        i0 = max(0, int(math.floor((miny - grid.oy) * self.res)))
        j1 = min(grid.w, int(math.ceil((maxx - grid.ox) * self.res)) + 1)
        i1 = min(grid.h, int(math.ceil((maxy - grid.oy) * self.res)) + 1)
        if j1 <= j0 or i1 <= i0:
            return
        xs = grid.ox + (np.arange(j0, j1) + 0.5) * cell
        ys = grid.oy + (np.arange(i0, i1) + 0.5) * cell
        xx, yy = np.meshgrid(xs, ys)
        shapely.prepare(g)
        hit = shapely.contains_xy(g, xx, yy)
        region = grid.occ[i0:i1, j0:j1]
        np.maximum(region, hit.astype(np.float32), out=region)

    # -- placement -----------------------------------------------------------
    def _best_position(self, grid: _Grid, occ_fft: np.ndarray, kern: _Kernel,
                       gravity: str) -> Optional[Tuple[float, int, int]]:
        kh, kw = kern.mask.shape
        if kh > grid.h or kw > grid.w:
            return None
        if kern.fft is None:
            kern.fft = sfft.rfft2(kern.mask[::-1, ::-1].astype(np.float32), self._fft_shape)
        full = sfft.irfft2(occ_fft * kern.fft, self._fft_shape)
        valid = full[kh - 1: grid.h, kw - 1: grid.w]
        free = valid < 0.5
        if not free.any():
            return None
        ys, xs = np.nonzero(free)
        if gravity == "top":
            # lowest bottom edge first (skyline), then leftmost
            score = (ys + kh) * 4.0 * grid.w + xs
        else:  # "left"
            score = (xs + kw) * 4.0 * grid.h + ys
        i = int(np.argmin(score))
        return float(score[i]), int(ys[i]), int(xs[i])

    def run(self, items: Sequence[NestItem], fixed: Iterable[BaseGeometry] = (),
            time_budget_s: float = 4.0, fill: bool = False, seed: int = 1) -> NestResult:
        """Place ``items``; with ``fill`` they are templates repeated until full.

        Deterministic orderings run first, then randomised restarts until the
        time budget is used up. Best = most stickers, then least used height.
        """
        import random

        fixed = list(fixed)
        start = time.monotonic()
        rng = random.Random(seed)

        def area(it: NestItem) -> float:
            return it.geom.area

        def height(it: NestItem) -> float:
            return it.geom.bounds[3] - it.geom.bounds[1]

        def width(it: NestItem) -> float:
            return it.geom.bounds[2] - it.geom.bounds[0]

        plans: List[Tuple[Callable[[NestItem], float], str]] = []
        for key_fn in (area, height, width, lambda it: max(width(it), height(it))):
            for gravity in ("top", "left"):
                plans.append((key_fn, gravity))

        best: Optional[NestResult] = None
        attempts = 0

        def better(res: NestResult) -> bool:
            return best is None or (len(res.placed), -res.used_height_mm) > (len(best.placed), -best.used_height_mm)

        def attempt(plan: Tuple[List[NestItem], str]) -> NestResult:
            ordered, gravity = plan
            return self._run_once(ordered, fixed, fill, start + max(time_budget_s, 1.0) * 3, gravity)

        def random_plan() -> Tuple[List[NestItem], str]:
            jitter = {id(it): area(it) * rng.uniform(0.6, 1.4) for it in items}
            return sorted(items, key=lambda it: -jitter[id(it)]), rng.choice(("top", "left"))

        queue = [(sorted(items, key=lambda it: -key_fn(it)), gravity) for key_fn, gravity in plans]
        # The first attempt runs alone: it builds the shared kernels (and their
        # FFTs); after that attempts only read shared state and run in
        # parallel on whatever CPU slots are free.
        first = attempt(queue.pop(0))
        attempts, best = 1, first
        for kern in self._kernels.values():
            if kern.fft is None:
                kern.fft = sfft.rfft2(kern.mask[::-1, ::-1].astype(np.float32), self._fft_shape)
        batch = max(1, min(8, CPU.workers))
        while True:
            if time.monotonic() - start > time_budget_s:
                break
            if not queue:
                if not fill and not best.unplaced:
                    break  # everything fits; restarts only polish compactness
                queue = [random_plan() for _ in range(batch)]
            todo, queue = queue[:batch], queue[batch:]
            for res in CPU.map(attempt, todo):
                attempts += 1
                if better(res):
                    best = res
        assert best is not None
        best.attempts = attempts
        return best

    def _run_once(self, items: Sequence[NestItem], fixed: List[BaseGeometry], fill: bool, deadline: float,
                  gravity: Optional[str] = None) -> NestResult:
        gravity = gravity or self.gravity
        grid = _Grid(self.width_mm, self.height_mm, self.edge_mm, self.spacing_mm, self.res)
        if grid.w <= 0 or grid.h <= 0:
            return NestResult(unplaced=[it.key for it in items])
        for g in fixed:
            self._mark(grid, g)
        max_kh = max_kw = 1
        for it in items:
            for rot in self._candidate_rotations(it):
                kern = self._kernel(it, rot)
                max_kh = max(max_kh, kern.mask.shape[0])
                max_kw = max(max_kw, kern.mask.shape[1])
        shape = (sfft.next_fast_len(grid.h + max_kh), sfft.next_fast_len(grid.w + max_kw, real=True))
        if shape != self._fft_shape:
            self._fft_shape = shape
            for kern in self._kernels.values():
                kern.fft = None

        result = NestResult()
        bottom = 0.0
        right = 0.0
        queue = list(items)
        alive = [True] * len(queue)
        counter = 0
        idx = 0
        occ_fft = sfft.rfft2(grid.occ, self._fft_shape)
        while True:
            if not fill and idx >= len(queue):
                break
            if fill:
                if not any(alive):
                    break
                while not alive[idx % len(queue)]:
                    idx += 1
            it = queue[idx % len(queue)]
            slot = idx % len(queue)
            idx += 1
            if time.monotonic() > deadline:
                if not fill:
                    result.unplaced.extend(q.key for q in queue[slot:])
                break
            choice = None
            for rot in self._candidate_rotations(it):
                kern = self._kernel(it, rot)
                pos = self._best_position(grid, occ_fft, kern, gravity)
                if pos is not None and (choice is None or pos[0] < choice[0]):
                    choice = (pos[0], pos[1], pos[2], kern)
            if choice is None:
                if fill:
                    alive[slot] = False
                else:
                    result.unplaced.append(it.key)
                continue
            _, py, px, kern = choice
            kh, kw = kern.mask.shape
            grid.occ[py: py + kh, px: px + kw] = np.maximum(grid.occ[py: py + kh, px: px + kw], kern.mask)
            occ_fft = sfft.rfft2(grid.occ, self._fft_shape)
            cx = grid.ox + px / self.res - kern.minx
            cy = grid.oy + py / self.res - kern.miny
            key = f"{it.key}#{counter}" if fill else it.key
            counter += 1
            result.placed[key] = (cx, cy, kern.rotation % 360.0)
            bottom = max(bottom, grid.oy + (py + kh) / self.res)
            right = max(right, grid.ox + (px + kw) / self.res)
            if fill and counter > 2000:
                break
        # compactness along the gravity axis
        result.used_height_mm = bottom if gravity == "top" else right * (self.height_mm / self.width_mm)
        return result
