"""Printer backends used by the print queue.

``UsbPrinter`` wraps the ported reference orchestrator unchanged.
``SimulatedPrinter`` walks through the same phases without hardware, for
development and tests. Exactly one thread prints on a printer at a time; which
printer gets a job is decided in jobs.py and pool.py. Status polls never interrupt a running job: while printing they return the
state the job itself last reported.
"""
from __future__ import annotations

import io
import logging
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from ..geometry.media import Media

log = logging.getLogger(__name__)

Progress = Callable[[str, Optional[float]], None]


@dataclass
class PrintResult:
    ok: bool
    message: str
    printer_job_id: Optional[int] = None
    detail: Dict = field(default_factory=dict)


class PrinterBackend:
    name = "base"
    printing = False

    def status(self, max_age: Optional[float] = None) -> Dict:
        """Current state, at most ``max_age`` seconds old (None: the backend's default)."""
        raise NotImplementedError

    def print_job(self, jpg: Path, plt: Optional[Path], media: Media, progress: Progress) -> PrintResult:
        raise NotImplementedError


class UsbPrinter(PrinterBackend):
    name = "usb"
    STATUS_TTL_S = 4.0

    def __init__(self, log_dir: Optional[Path] = None):
        self.usb_config: Any = None  # transport.USBConfig of the printer, kept up to date by the pool
        self.log_dir = log_dir
        self._usb = threading.Lock()
        self._busy_status: Optional[Dict] = None
        self._cache: Optional[Dict] = None
        self._cache_t = 0.0

    @staticmethod
    def preload() -> None:
        # Load the whole print path now: a package upgrade replaces these files
        # on disk while a print may be running, and a print must never pick up
        # half of the new version through a late import.
        from PIL import Image
        Image.preinit()  # the JPEG/PNG plugins, which Pillow otherwise loads on first use
        from . import jpeg, logging_utils, orchestrator, transport  # noqa: F401

    @property
    def printing(self) -> bool:
        return self._busy_status is not None

    def _logger(self):
        from .logging_utils import SessionLogger

        if self.log_dir:
            stamp = f"{time.strftime('%Y%m%d-%H%M%S')}-usb{self.usb_config.bus}-{self.usb_config.address}"
            return SessionLogger(self.log_dir / f"session-{stamp}", keep_json=True)
        return SessionLogger(None, keep_json=False)

    def status(self, max_age: Optional[float] = None) -> Dict:
        if self._busy_status is not None:
            return dict(self._busy_status)
        if self._cache and time.monotonic() - self._cache_t < (self.STATUS_TTL_S if max_age is None else max_age):
            return dict(self._cache)
        if not self._usb.acquire(blocking=False):
            return dict(self._busy_status or self._cache or {"connected": True, "state": "busy", "label": "Busy"})
        try:
            st = self._query_status()
        finally:
            self._usb.release()
        self._cache, self._cache_t = st, time.monotonic()
        return dict(st)

    def _query_status(self) -> Dict:
        from .orchestrator import PixcutClient, _describe_alerts, _scalar_string
        from .transport import USBTransport

        client = PixcutClient(USBTransport(self.usb_config), self._logger())
        try:
            client.open()
            resp = client._send_json(
                {"method": "get-prop", "params": ["printer-state", "printer-sub-state", "printer-state-alerts", "media-size"]},
                expect_response=True, quiet=True, timeout_s=5.0,
            ) or {}
        except Exception as exc:
            return {"connected": False, "state": "error", "label": "Cannot talk to printer", "detail": str(exc)}
        finally:
            try:
                client.close()
            except Exception:
                pass
        props = resp.get("result") if isinstance(resp, dict) else None
        props = props if isinstance(props, list) else []
        state = _scalar_string(props[0]) if props else None
        sub = props[1] if len(props) > 1 else None
        alerts = props[2] if len(props) > 2 else None
        media = props[3] if len(props) > 3 else None
        if isinstance(media, dict):
            media = media.get("media-size")
        return {
            "connected": True,
            "state": {"10": "initializing", "20": "ready", "30": "asleep", "40": "busy", "50": "off", "60": "error"}.get(state or "", "unknown"),
            "label": client._human_printer_state(state) if state else "Unknown",
            "sub_state": client._human_printer_sub_state(sub) if sub is not None else None,
            "alerts": _describe_alerts(alerts) if alerts else "",
            "media_size": media,
        }

    def print_job(self, jpg: Path, plt: Optional[Path], media: Media, progress: Progress) -> PrintResult:
        from .orchestrator import JobConfig, _describe_alerts, run_job_session
        from .transport import USBTransport

        with self._usb:
            self._busy_status = {"connected": True, "state": "busy", "label": "Printing", "detail": "Starting job"}
            try:
                transport = USBTransport(self.usb_config)

                def cb(msg: str) -> None:
                    self._busy_status = {"connected": True, "state": "busy", "label": "Printing", "detail": msg}
                    progress(msg, None)

                progress("Uploading to printer…", None)
                job_cfg = JobConfig(media_size=media.media_size, media_type=media.media_type,
                                    job_type=600 if plt else 0)
                result = run_job_session(
                    transport=transport,
                    logger=self._logger(),
                    jpg_path=jpg,
                    plt_path=plt,
                    job_cfg=job_cfg,
                    mode="combo" if plt else "print",
                    status_callback=cb,
                )
            except Exception as exc:  # preflight refusals, USB errors
                log.exception("print job failed")
                return PrintResult(False, str(exc))
            finally:
                self._busy_status = None
                self._cache = None
        if result.get("error"):
            alerts = result.get("alerts")
            msg = result.get("message") or (_describe_alerts(alerts) if alerts else None) or str(result["error"])
            return PrintResult(False, msg, result.get("job_id"), {"error": result.get("error")})
        return PrintResult(True, "Print and cut complete" if plt else "Print complete", result.get("job_id"))


class SimulatedPrinter(PrinterBackend):
    """Pretends to print: validates the payloads and reports progress."""

    name = "simulator"

    def __init__(self, seconds: float = 6.0, fail_next: bool = False):
        self.seconds = seconds
        self.fail_next = fail_next
        self.jobs: list = []
        self._busy: Optional[Dict] = None
        self._job_id = 100
        self.media_size: Optional[int] = None  # paper code it reports
        self.offline: Optional[Dict] = None  # status to report instead of "ready"

    @property
    def printing(self) -> bool:
        return self._busy is not None

    def status(self, max_age: Optional[float] = None) -> Dict:
        if self._busy:
            return dict(self._busy)
        if self.offline:
            return dict(self.offline)
        return {"connected": True, "state": "ready", "label": "Ready (simulated)", "simulated": True,
                "media_size": self.media_size}

    def print_job(self, jpg: Path, plt: Optional[Path], media: Media, progress: Progress) -> PrintResult:
        from PIL import Image

        from .orchestrator import MAX_JPG_BYTES, _prepare_jpg_for_printer

        data = _prepare_jpg_for_printer(jpg.read_bytes(), media.media_size)
        if len(data) > MAX_JPG_BYTES:
            return PrintResult(False, "JPEG exceeds the printer's 1 MiB limit")
        with Image.open(io.BytesIO(data)) as im:
            size = im.size
        self._job_id += 1
        steps = [("Uploading to printer…", 0.1), ("Printing…", 0.5)]
        if plt:
            steps.append(("Cutting…", 0.85))
        per = self.seconds / len(steps)
        for msg, frac in steps:
            self._busy = {"connected": True, "state": "busy", "label": "Printing (simulated)", "detail": msg, "simulated": True}
            progress(msg, frac)
            time.sleep(per)
        self._busy = None
        self.jobs.append({"jpg_size": size, "plt": plt.read_text() if plt else None})
        if self.fail_next:
            self.fail_next = False
            return PrintResult(False, "Simulated paper jam", self._job_id)
        return PrintResult(True, "Print and cut complete (simulated)" if plt else "Print complete (simulated)",
                           self._job_id, {"raster": size})
