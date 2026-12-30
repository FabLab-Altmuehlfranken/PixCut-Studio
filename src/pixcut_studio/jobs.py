"""Print job queue: submit -> approve -> print (one at a time per printer).

Lifecycle::

    pending --approve--> queued --worker--> printing --> done
       |                   |                    \\-----> failed --retry--> queued
       +--reject--> rejected
       +--cancel--> cancelled (owner or staff, before printing starts)

The print and cut files are generated once, at submission, from the sheet
snapshot, and stored with the job. Staff approve exactly those cut paths (preview
drawn from the parsed cut file). Only the knife pressure is still open: it
is set per material, so it is filled in when the print starts. The resulting
file is validated with the current safety limits right before it is sent.

Several printers share the queue. Jobs are handed out oldest first, each to the
printer that is ready, has the right size and material loaded and has the highest priority; equal
priorities take turns (see pool.choose). A job no printer can take right now
waits and lets the jobs behind it pass.
"""
from __future__ import annotations

import logging
import re
import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .config import BUILTIN_PRESETS, DEFAULT_PRESET, CutPreset, SettingsStore, StudioSettings
from .access import Viewer, or_kiosk
from .db import Database, now
from .geometry.media import get_media
from .geometry.plt import PerfSettings, PltLimits, validate_plt
from .library import Library
from .model import Sheet
from .printer.pool import Printer, PrinterPool, choose
from .sheet import build_artifacts

log = logging.getLogger(__name__)

ACTIVE = ("pending", "queued", "printing")
FINAL = ("done", "failed", "rejected", "cancelled")


class JobError(ValueError):
    pass


def limits_from(s: StudioSettings, pressure: bool = True) -> PltLimits:
    """Safety limits for a cut file; without ``pressure`` for one whose knife
    pressure is not final yet."""
    return PltLimits(kp_min=1, kp_max=s.kp_max if pressure else 100, edge_margin_mm=max(0.5, s.edge_margin_mm - 0.5),
                     max_cut_length_mm=s.max_cut_length_mm)


def with_pressure(plt: str, report: Dict[str, Any], preset: CutPreset) -> str:
    """The stored cut file with the knife pressures of ``preset``."""
    kiss, perf = report["kp"], (report.get("perf") or {}).get("kp")
    if perf == kiss:  # made by an older version with one pressure for both: cannot tell them apart
        return plt
    new = {kiss: preset.kp, perf: preset.perf_kp}
    return re.sub(r"\bKP(\d+)\b", lambda m: f"KP{new[int(m[1])]}", plt)


def material_of(job: Dict[str, Any]) -> str:
    return job["sheet"].get("material", DEFAULT_PRESET)  # older jobs have none


class JobQueue:
    # While approved jobs wait, look this often whether a printer can take one
    # (it was switched on, got paper, finished cooling down).
    POLL_S = 3.0

    def __init__(self, db: Database, data_dir: Path, library: Library, settings: SettingsStore,
                 printers: PrinterPool, on_change: Optional[Callable[[], None]] = None):
        self.db = db
        self.dir = data_dir / "jobs"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.library = library
        self.settings = settings
        self.printers = printers
        self.on_change = on_change or (lambda: None)
        self._cv = threading.Condition()
        self._stop = False
        self._thread: Optional[threading.Thread] = None  # hands out the jobs
        self._running: Dict[str, threading.Thread] = {}  # printer id -> its current print
        self._changed = False  # something happened since the last look at the queue
        # A job interrupted by a restart must not silently print again.
        for j in self.db.query("SELECT id FROM jobs WHERE status='printing'"):
            self._set(j["id"], status="failed", message="Server restarted while this job was printing; check the printer before retrying.")

    # ------------------------------------------------------------------ queries
    def get(self, job_id: str) -> Optional[Dict[str, Any]]:
        return self.db.one("SELECT * FROM jobs WHERE id=?", (job_id,))

    def require(self, job_id: str) -> Dict[str, Any]:
        j = self.get(job_id)
        if not j:
            raise KeyError(job_id)
        return j

    def list(self, include_final: bool = True, limit: int = 200) -> List[Dict[str, Any]]:
        if include_final:
            return self.db.query("SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?", (limit,))
        marks = ",".join("?" for _ in ACTIVE)
        return self.db.query(f"SELECT * FROM jobs WHERE status IN ({marks}) ORDER BY created_at", ACTIVE)

    def public(self, j: Dict[str, Any], viewer: Optional[Viewer] = None) -> Dict[str, Any]:
        """A job as shown to ``viewer``. Other browsers' jobs stay in the
        list (queue positions) but without name, note, owner or details,
        unless the queue is shared: then name, owner and preview show."""
        v = or_kiosk(viewer)
        full = v.sees_owner_of(j)
        named = v.sees_job(j)
        report = j.get("report") or {}
        cut = report.get("plt")
        if cut and j["status"] in ("pending", "queued"):
            cut = {**cut, "kp_values": []}  # not known before a printer has the job
        material = ""
        if j["sheet"] and get_media(j["sheet"]["media"]).can_cut:
            preset = self.settings.get().all_presets().get(material_of(j))
            material = report.get("preset") or (preset.name if preset else "")
        position = None
        if j["status"] == "queued":
            ahead = self.db.one("SELECT COUNT(*) AS n FROM jobs WHERE status='queued' AND approved_at < ?",
                                (j["approved_at"] or 0,))
            position = (ahead or {"n": 0})["n"] + 1
        return {
            "id": j["id"],
            "draft_id": j["draft_id"],
            "name": j["name"] if named else "",
            "owner": j["owner"] if named else "",
            "note": j["note"] if full else "",
            "mine": v.owns(j),
            "details": named,
            "status": j["status"],
            "message": j["message"] if full else "",  # e.g. a rejection reason meant for the submitter
            "progress": j["progress"],
            "position": position,
            "printer": j["printer_name"],
            "media": (j["sheet"] or {}).get("media"),
            "material": material,
            "count": len((j["sheet"] or {}).get("placements", [])),
            "issues": report.get("issues", []) if full else [],
            "cut": cut if full else None,
            "jpeg_bytes": report.get("jpeg_bytes"),
            "created_at": j["created_at"],
            "approved_at": j["approved_at"],
            "started_at": j["started_at"],
            "finished_at": j["finished_at"],
        }

    def file(self, job_id: str, name: str) -> Path:
        if name not in ("print.jpg", "cut.plt", "preview.png", "sheet.json"):
            raise KeyError(name)
        p = self.dir / job_id / name
        if not p.exists():
            raise KeyError(name)
        return p

    # ------------------------------------------------------------------ transitions
    def _set(self, job_id: str, **values: Any) -> None:
        values["updated_at"] = now()
        self.db.update("jobs", job_id, values)
        self.on_change()

    def waiting_for_preset(self, preset_id: str) -> bool:
        return any(material_of(j) == preset_id for j in self.list(include_final=False))

    def submit(self, sheet: Sheet, *, name: str, owner: str, note: str = "", draft_id: Optional[str] = None,
               client: str = "", auto_approve: bool = False, owner_key: str = "") -> Dict[str, Any]:
        """Render and validate the sheet, then store a pending job.

        Raises JobError with the blocking issues if the sheet cannot be printed.
        """
        s = self.settings.get()
        # Placeholder pressures, replaced in _print(); they must differ from each other
        std = BUILTIN_PRESETS[DEFAULT_PRESET]
        perf = PerfSettings(s.perf_enabled, std.perf_kp, s.perf_dash_mm, s.perf_gap_mm)
        art = build_artifacts(sheet, self.library, kp=std.kp, perf=perf, limits=limits_from(s, pressure=False),
                              edge_margin_mm=s.edge_margin_mm, bleed_mm=s.bleed_mm, materials=s.all_presets())
        errors = [i.message for i in art.issues if i.level == "error"]
        if art.plt_report and not art.plt_report.ok:
            errors += art.plt_report.errors
        if errors:
            raise JobError("; ".join(dict.fromkeys(errors)))

        job_id = uuid.uuid4().hex
        d = self.dir / job_id
        d.mkdir(parents=True)
        (d / "print.jpg").write_bytes(art.jpeg)
        if art.plt is not None:
            (d / "cut.plt").write_text(art.plt, encoding="ascii")
        (d / "preview.png").write_bytes(art.preview_png)
        (d / "sheet.json").write_text(sheet.model_dump_json(indent=2))
        report = {
            "issues": [i.model_dump() for i in art.issues],
            "plt": art.plt_report.to_dict() if art.plt_report else None,
            "jpeg_bytes": len(art.jpeg),
            "jpeg_quality": art.jpeg_quality,
            "kp": std.kp,
            "perf": perf.__dict__ if perf.enabled else None,
        }
        t = now()
        self.db.insert("jobs", {
            "id": job_id, "draft_id": draft_id, "name": (name or "Sheet")[:120], "owner": owner[:64], "owner_key": owner_key,
            "note": note[:500], "client": client[:64], "sheet": sheet.model_dump(),
            "status": "queued" if auto_approve else "pending",
            "message": "Waiting for the printer" if auto_approve else "Waiting for staff approval",
            "report": report, "created_at": t, "updated_at": t, "approved_at": t if auto_approve else None,
        })
        self.on_change()
        if auto_approve:
            self.wake()
        return self.require(job_id)

    def approve(self, job_id: str) -> Dict[str, Any]:
        j = self.require(job_id)
        if j["status"] != "pending":
            raise JobError(f"job is {j['status']}, not pending")
        self._revalidate(j)
        self._set(job_id, status="queued", approved_at=now(), message="Waiting for the printer")
        self.wake()
        return self.require(job_id)

    def reject(self, job_id: str, reason: str = "") -> Dict[str, Any]:
        j = self.require(job_id)
        if j["status"] not in ("pending", "queued"):
            raise JobError(f"job is {j['status']}")
        self._set(job_id, status="rejected", message=reason[:300] or "Rejected by staff", finished_at=now())
        return self.require(job_id)

    def cancel(self, job_id: str) -> Dict[str, Any]:
        with self._cv:
            j = self.require(job_id)
            if j["status"] not in ("pending", "queued"):
                raise JobError("only jobs that have not started printing can be cancelled")
            self._set(job_id, status="cancelled", message="Cancelled", finished_at=now())
        return self.require(job_id)

    def retry(self, job_id: str) -> Dict[str, Any]:
        j = self.require(job_id)
        if j["status"] != "failed":
            raise JobError("only failed jobs can be retried")
        self._revalidate(j)
        self._set(job_id, status="queued", approved_at=now(), message="Waiting for the printer", progress=None,
                  started_at=None, finished_at=None, printer_id=None, printer_name="")
        self.wake()
        return self.require(job_id)

    def delete(self, job_id: str) -> None:
        j = self.require(job_id)
        if j["status"] == "printing":
            raise JobError("cannot delete a job while it is printing")
        self.db.execute("DELETE FROM jobs WHERE id=?", (job_id,))
        shutil.rmtree(self.dir / job_id, ignore_errors=True)
        self.on_change()

    def _revalidate(self, j: Dict[str, Any]) -> None:
        media = get_media(j["sheet"]["media"])
        if not media.can_cut:
            return
        plt_path = self.dir / j["id"] / "cut.plt"
        rep = validate_plt(plt_path.read_text(encoding="ascii"), media, limits_from(self.settings.get(), pressure=False))
        if not rep.ok:
            raise JobError("cut file failed the safety check: " + "; ".join(rep.errors))

    # ------------------------------------------------------------------ worker
    def wake(self) -> None:
        """Look at the queue again: a job, a printer or its settings changed."""
        with self._cv:
            self._changed = True
            self._cv.notify_all()

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return  # exactly one thread hands out jobs
        self._stop = False
        self._thread = threading.Thread(target=self._loop, name="print-queue", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 10.0) -> None:
        """Stop the worker: no new job starts, and prints in progress may
        finish for up to ``timeout`` seconds (an interrupted print wastes a
        sheet, and is marked failed at the next start)."""
        deadline = time.monotonic() + timeout
        with self._cv:
            self._stop = True
            self._cv.notify_all()
            running = list(self._running.values())
        if running:
            log.warning("waiting up to %.0f s for %d running print(s) to finish before stopping", timeout, len(running))
        for t in [*running, self._thread]:
            if t is not None:
                t.join(max(0.0, deadline - time.monotonic()))
        if any(t.is_alive() for t in running):
            log.error("stopping while a print is still running")

    def _loop(self) -> None:
        while True:
            with self._cv:
                if self._stop:
                    return
                self._changed = False
            try:
                waiting = self._hand_out()
            except Exception:
                log.exception("could not hand out print jobs")
                waiting = True
            with self._cv:
                if not self._changed and not self._stop:
                    self._cv.wait(timeout=self.POLL_S if waiting else 30)

    def _hand_out(self) -> bool:
        """Start every waiting job that a printer can take now. Returns whether
        jobs are still waiting."""
        jobs = self.db.query("SELECT * FROM jobs WHERE status='queued' ORDER BY approved_at, rowid")
        if not jobs:
            return False
        printers = [p for p in self.printers.list(max_age=1.0) if p.enabled]
        with self._cv:
            free = [p for p in printers if p.ready and p.id not in self._running]
        waiting = False
        for job in jobs:
            media = job["sheet"]["media"]
            material = material_of(job)
            printer = choose(free, media, material)
            if printer is None:
                waiting = True
                message = self._why_waiting(printers, media, material)
                if job["message"] != message:
                    # only if still queued: it may have been cancelled meanwhile
                    if self.db.update("jobs", job["id"], {"message": message}, "AND status='queued'"):
                        self.on_change()
            elif self._begin(job, printer):
                free.remove(printer)
        return waiting

    def _why_waiting(self, printers: List[Printer], media_key: str, material: str) -> str:
        connected = [p for p in printers if p.connected]
        right_size = [p for p in connected if p.paper in (None, media_key)]
        fitting = [p for p in connected if p.accepts(media_key, material)]
        with self._cv:
            busy = any(p.id in self._running or p.status.get("state") == "busy" for p in fitting)
        if not connected:
            return "Waiting: no printer is connected"
        if not right_size:
            return f"Waiting for a printer with this paper: {get_media(media_key).label}"
        if not fitting:
            preset = self.settings.get().all_presets().get(material)
            return f"Waiting for a printer with this material: {preset.name if preset else '?'}"
        if not busy and not any(p.ready for p in fitting):
            return "Waiting: the printer is not ready"
        return "Waiting for the printer"

    def _begin(self, job: Dict[str, Any], printer: Printer) -> bool:
        """Move a job from queued to printing and start it; False if someone
        else changed it (or the queue stops)."""
        with self._cv:
            if self._stop or printer.id in self._running:
                return False
            t = now()
            if not self.db.update("jobs", job["id"], {
                    "status": "printing", "started_at": t, "updated_at": t, "message": "Starting", "progress": 0,
                    "printer_id": printer.id, "printer_name": printer.name}, "AND status='queued'"):
                return False
            self.printers.took_job(printer.id)
            thread = threading.Thread(target=self._run, args=(job, printer.id), name=f"print-{printer.id[:8]}", daemon=True)
            self._running[printer.id] = thread
            thread.start()
        self.on_change()
        return True

    def _run(self, job: Dict[str, Any], printer_id: str) -> None:
        try:
            self._print(job, printer_id)
        except Exception:
            log.exception("job %s", job["id"])
        finally:
            with self._cv:
                self._running.pop(printer_id, None)
            self.wake()

    def _print(self, job: Dict[str, Any], printer_id: str) -> None:
        job_id = job["id"]
        media = get_media(job["sheet"]["media"])
        d = self.dir / job_id
        plt = None
        try:
            printer = self.printers.backend(printer_id)
            if media.can_cut:
                s = self.settings.get()
                preset = s.all_presets().get(material_of(job))
                if preset is None:
                    raise JobError("The material of this sheet no longer exists.")
                text = with_pressure((d / "cut.plt").read_text(encoding="ascii"), job["report"], preset)
                rep = validate_plt(text, media, limits_from(s))
                if not rep.ok:
                    raise JobError("cut file failed the safety check: " + "; ".join(rep.errors))
                plt = d / "sent.plt"
                plt.write_text(text, encoding="ascii")
                self._set(job_id, report={**job["report"], "plt": rep.to_dict(), "preset": preset.name})

            def progress(msg: str, frac: Optional[float]) -> None:
                self._set(job_id, message=msg[:300], progress=frac)

            res = printer.print_job(d / "print.jpg", plt, media, progress)
        except Exception as exc:
            log.exception("job %s failed", job_id)
            self._set(job_id, status="failed", message=str(exc)[:500], finished_at=now())
            return
        self._set(job_id, status="done" if res.ok else "failed", message=res.message[:500],
                  printer_job_id=res.printer_job_id, finished_at=now(), progress=1.0 if res.ok else None)

