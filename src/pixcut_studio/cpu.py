"""A shared limit on CPU-heavy work.

Image processing, cutlines, nesting and print rendering run in request
threads. numpy/scipy release the GIL, so threads really run in parallel; left
alone, a burst of requests would start as many heavy computations as there are
request threads and starve the kiosk's own browser. Every heavy step therefore
runs inside a *slot*: at most ``workers`` at a time, the rest wait their turn
(first come, first served).

Slots are re-entrant per thread, so heavy code may call other heavy code
without deadlocking. ``map`` lets one big task spread over slots that are
free right now, never over ones that other work is waiting for.
"""
from __future__ import annotations

import itertools
import os
import threading
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from typing import Callable, Dict, Iterator, List, Optional, Sequence, TypeVar

T = TypeVar("T")
R = TypeVar("R")


class CpuBusy(RuntimeError):
    """No slot became free within the wait limit."""


def default_workers() -> int:
    # keep one core for the kiosk browser and the web server itself
    return max(1, (os.cpu_count() or 2) - 1)


class CpuLimiter:
    def __init__(self, workers: Optional[int] = None, max_wait_s: float = 120.0):
        self.workers = 1
        self.max_wait_s = max_wait_s
        self._local = threading.local()
        self._cond = threading.Condition()
        self._busy = 0
        self._line: "deque[int]" = deque()  # waiting tickets, first come first served
        self._tickets = itertools.count()
        self.configure(workers or default_workers())

    def configure(self, workers: int, max_wait_s: Optional[float] = None) -> None:
        with self._cond:
            self.workers = max(1, int(workers))
            if max_wait_s is not None:
                self.max_wait_s = max_wait_s
            self._cond.notify_all()

    # ---------------------------------------------------------------- slots
    def _held(self) -> bool:
        return getattr(self._local, "depth", 0) > 0

    def _acquire(self, timeout: Optional[float]) -> None:
        with self._cond:
            ticket = next(self._tickets)
            self._line.append(ticket)
            try:
                if not self._cond.wait_for(lambda: self._line[0] == ticket and self._busy < self.workers,
                                           timeout=timeout):
                    raise CpuBusy("the server is busy processing other requests; please try again")
                self._busy += 1
            finally:
                self._line.remove(ticket)
                self._cond.notify_all()  # the next in line may go now

    def _try_acquire(self) -> bool:
        with self._cond:
            # don't take a slot that queued work is waiting for
            if self._busy < self.workers and not self._line:
                self._busy += 1
                return True
            return False

    def _release(self, n: int = 1) -> None:
        with self._cond:
            self._busy -= n
            self._cond.notify_all()

    @contextmanager
    def slot(self, timeout: Optional[float] = None) -> Iterator[None]:
        """Run the block in a CPU slot (waiting for one if needed)."""
        if self._held():
            self._local.depth += 1
            try:
                yield
            finally:
                self._local.depth -= 1
            return
        self._acquire(self.max_wait_s if timeout is None else timeout)
        self._local.depth = 1
        try:
            yield
        finally:
            self._local.depth = 0
            self._release()

    def run(self, fn: Callable[[], R]) -> R:
        with self.slot():
            return fn()

    # ---------------------------------------------------------------- parallel
    def map(self, fn: Callable[[T], R], items: Sequence[T], max_parallel: Optional[int] = None) -> List[R]:
        """``[fn(x) for x in items]``, spread over the caller's slot plus any
        slots that are free right now. Falls back to serial under load."""
        items = list(items)
        if len(items) < 2:
            with self.slot():
                return [fn(x) for x in items]

        def in_slot(x: T) -> R:
            # a pool thread runs on a slot already counted for this call
            self._local.depth = 1
            try:
                return fn(x)
            finally:
                self._local.depth = 0

        with self.slot():  # the caller's own slot first, then whatever is free
            limit = min(len(items), max_parallel or len(items)) - 1
            extra = 0
            while extra < limit and self._try_acquire():
                extra += 1
            if extra == 0:
                return [fn(x) for x in items]
            try:
                with ThreadPoolExecutor(max_workers=extra + 1, thread_name_prefix="pixcut-studio-cpu") as ex:
                    return list(ex.map(in_slot, items))
            finally:
                self._release(extra)

    # ---------------------------------------------------------------- status
    def status(self) -> Dict[str, int]:
        with self._cond:
            return {"workers": self.workers, "busy": self._busy, "waiting": len(self._line)}


CPU = CpuLimiter()
