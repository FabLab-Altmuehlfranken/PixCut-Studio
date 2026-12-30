"""The printers that share the print queue.

A *source* finds the connected printers (USB, or a fixed list for the simulator
and tests). The pool remembers every printer it has seen, with the settings
staff gave it: name, loaded paper, loaded material, priority, and whether it takes
jobs.

A printer is recognised by its USB serial number, or by the USB port it is
plugged into if it has none (or shares it with another connected printer).
"""
from __future__ import annotations

import logging
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from ..config import DEFAULT_PRESET
from ..db import Database, now
from ..geometry.media import MEDIA, Media, get_media, media_for_code
from .backend import PrinterBackend, UsbPrinter

log = logging.getLogger(__name__)

AUTO = "auto"  # the paper the printer reports, or any if it reports none we know
ANY = "any"  # every paper; the printer itself refuses a wrong one
MAX_PRIORITY = 99


class PrinterError(ValueError):
    pass


@dataclass(frozen=True)
class Found:
    """A connected printer, as a source sees it."""
    serial: str
    port: str
    product: str
    device: Any = None


class FixedPrinters:
    """Printers that are always there: simulated ones and tests."""

    def __init__(self, printers: Sequence[PrinterBackend]):
        self.printers = list(printers)
        self.name = self.printers[0].name if self.printers else "none"

    def scan(self) -> List[Found]:
        return [Found("", f"{p.name}-{i}", "Printer", p) for i, p in enumerate(self.printers, 1)]

    def backend(self, found: Found, old: Optional[PrinterBackend]) -> PrinterBackend:
        return found.device


class UsbPrinters:
    name = "usb"

    def __init__(self, vid: Optional[int] = None, pid: Optional[int] = None, auto_detect: bool = True,
                 log_dir: Optional[Path] = None):
        self.vid, self.pid, self.auto_detect, self.log_dir = vid, pid, auto_detect, log_dir
        UsbPrinter.preload()

    def scan(self) -> List[Found]:
        from .transport import find_printers

        if not self.auto_detect and (self.vid is None or self.pid is None):
            raise RuntimeError("USB auto-detect is off and no VID/PID configured")
        return [Found(d.serial, d.port, d.product or "Printer", d.config) for d in find_printers(self.vid, self.pid)]

    def backend(self, found: Found, old: Optional[PrinterBackend]) -> PrinterBackend:
        p = old if isinstance(old, UsbPrinter) else UsbPrinter(self.log_dir)
        p.usb_config = found.device
        return p


@dataclass
class Printer:
    """One printer with its settings and current status."""
    id: str
    name: str
    material: str  # AUTO, ANY or a media key
    priority: int  # higher takes jobs first
    enabled: bool
    last_job_at: float
    serial: str = ""
    port: str = ""
    preset: str = DEFAULT_PRESET  # id of the loaded material, see config.CutPreset
    status: Dict[str, Any] = field(default_factory=dict)

    @property
    def connected(self) -> bool:
        return bool(self.status.get("connected"))

    @property
    def ready(self) -> bool:
        return self.connected and self.status.get("state") == "ready"

    @property
    def detected(self) -> Optional[Media]:
        return media_for_code(self.status.get("media_size"))

    @property
    def paper(self) -> Optional[str]:
        """Key of the loaded paper; None if unknown (it then gets every job)."""
        if self.material == AUTO:
            return self.detected.key if self.detected else None
        return None if self.material == ANY else self.material

    def accepts(self, media_key: str, material: str = DEFAULT_PRESET) -> bool:
        """Whether a sheet of this size and material can be made here. The
        material only matters for sheets that are cut."""
        return self.paper in (None, media_key) and (material == self.preset or not get_media(media_key).can_cut)

    def to_dict(self, staff: bool = False) -> Dict[str, Any]:
        out = {k: v for k, v in self.status.items() if k != "media_size"}
        out.update(id=self.id, name=self.name, paper=self.paper, enabled=self.enabled, preset=self.preset)
        if staff:
            out.update(material=self.material, priority=self.priority, serial=self.serial, port=self.port,
                       detected=self.detected.key if self.detected else None)
        return out


def choose(printers: Sequence[Printer], media_key: str, material: str = DEFAULT_PRESET) -> Optional[Printer]:
    """The printer that gets a job: of those with the right sheets loaded the one with
    the highest priority; equal ones take turns (longest without a job first)."""
    fitting = [p for p in printers if p.accepts(media_key, material)]
    return min(fitting, key=lambda p: (-p.priority, p.last_job_at), default=None)


class PrinterPool:
    SCAN_S = 2.0

    def __init__(self, db: Database, source: Any, on_change: Optional[Callable[[], None]] = None):
        self.db = db
        self.source = source
        self.on_change = on_change or (lambda: None)
        self.error = ""  # why looking for printers failed
        self._lock = threading.RLock()
        self._backends: Dict[str, PrinterBackend] = {}
        self._online: set = set()
        self._scanned_at = float("-inf")

    # ------------------------------------------------------------------ finding printers
    def scan(self) -> None:
        with self._lock:
            if time.monotonic() - self._scanned_at < self.SCAN_S:
                return
            try:
                found, error = self.source.scan(), ""
            except Exception as exc:
                found, error = [], str(exc)
            if error and error != self.error:
                log.warning("cannot look for printers: %s", error)
            self.error = error
            before = set(self._online)
            self._online = set()
            for f, row in self._recognise(found):
                self._online.add(row["id"])
                self._backends[row["id"]] = self.source.backend(f, self._backends.get(row["id"]))
            self._scanned_at = time.monotonic()
            changed = before != self._online
        if changed:
            self.on_change()

    def _recognise(self, found: List[Found]) -> List[tuple]:
        """Pair each connected printer with its remembered row (new ones get one)."""
        rows = self._rows()
        pairs, left = [], []
        for f in found:  # same printer, same port
            row = next((r for r in rows if (r["serial"], r["port"]) == (f.serial, f.port)), None)
            if row:
                rows.remove(row)
                pairs.append((f, row))
            else:
                left.append(f)
        for f in left:  # plugged in elsewhere: only a serial number proves that
            row = next((r for r in rows if f.serial and r["serial"] == f.serial), None)
            if row:
                rows.remove(row)
                self.db.update("printers", row["id"], {"port": f.port})
            else:
                row = self._add(f)
            pairs.append((f, row))
        return pairs

    def _add(self, f: Found) -> Dict[str, Any]:
        names = {r["name"] for r in self._rows()}
        base = f.product[:32]
        name = next(n for i in range(1, 1000) if (n := base if i == 1 else f"{base} {i}") not in names)
        row = {"id": uuid.uuid4().hex, "serial": f.serial, "port": f.port, "name": name, "created_at": now()}
        self.db.insert("printers", row)
        log.info("new printer %r (serial %s, port %s)", name, f.serial or "none", f.port)
        return row

    def _rows(self) -> List[Dict[str, Any]]:
        return self.db.query("SELECT * FROM printers ORDER BY created_at, rowid")

    # ------------------------------------------------------------------ state
    def list(self, max_age: Optional[float] = None) -> List[Printer]:
        """All known printers with their status, at most ``max_age`` seconds old."""
        self.scan()
        with self._lock:
            rows, online, backends = self._rows(), set(self._online), dict(self._backends)

        def status(r: Dict[str, Any]) -> Dict[str, Any]:
            b = backends.get(r["id"])
            if b is None or not (r["id"] in online or b.printing):
                return {"connected": False, "state": "disconnected", "label": "Not connected"}
            return b.status(max_age)

        if len(online) > 1:  # one that does not answer must not add up with the others
            with ThreadPoolExecutor(max_workers=min(8, len(rows))) as ex:
                states = list(ex.map(status, rows))
        else:
            states = [status(r) for r in rows]
        return [Printer(id=r["id"], name=r["name"], material=r["material"], priority=r["priority"],
                        enabled=bool(r["enabled"]), last_job_at=r["last_job_at"], serial=r["serial"], port=r["port"],
                        preset=r["preset"], status=s) for r, s in zip(rows, states)]

    def backend(self, printer_id: str) -> PrinterBackend:
        with self._lock:
            return self._backends[printer_id]

    def loaded_presets(self) -> set:
        """Ids of the materials in printers that take jobs."""
        return {r["preset"] for r in self._rows()
                if r["enabled"] and (r["material"] not in MEDIA or MEDIA[r["material"]].can_cut)}

    def took_job(self, printer_id: str) -> None:
        self.db.update("printers", printer_id, {"last_job_at": now()})

    # ------------------------------------------------------------------ settings
    def update(self, printer_id: str, **changes: Any) -> None:
        if not self.db.one("SELECT id FROM printers WHERE id=?", (printer_id,)):
            raise KeyError(printer_id)
        if "name" in changes:
            changes["name"] = changes["name"].strip()
            if not changes["name"]:
                raise PrinterError("The printer needs a name.")
        if changes.get("material", AUTO) not in (AUTO, ANY, *MEDIA):
            raise PrinterError("unknown paper")
        if changes:
            self.db.update("printers", printer_id, changes)
            self.on_change()

    def using_preset(self, preset_id: str) -> List[str]:
        """Names of the printers that use this preset."""
        return [r["name"] for r in self._rows() if r["preset"] == preset_id]

    def forget(self, printer_id: str) -> None:
        self.scan()
        with self._lock:
            b = self._backends.get(printer_id)
            if printer_id in self._online or (b is not None and b.printing):
                raise PrinterError("Unplug the printer before removing it.")
            if not self.db.execute("DELETE FROM printers WHERE id=?", (printer_id,)):
                raise KeyError(printer_id)
            self._backends.pop(printer_id, None)
        self.on_change()
