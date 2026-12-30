"""HTTP API and static frontend for PixCut Studio."""
from __future__ import annotations

import asyncio
import io
import logging
import os
import re
import secrets
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Callable, Dict, List, Literal, Optional, Sequence

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError

from .. import __version__
from ..access import Viewer
from ..arrange import arrange
from ..cpu import CPU, CpuBusy
from ..config import BUILTIN_PRESETS, CutPreset, ServerConfig, SettingsStore, StudioSettings, check_pin, hash_pin
from ..db import Database
from ..drafts import DraftConflict, Drafts
from ..geometry.media import MEDIA
from ..jobs import JobError, JobQueue
from ..library import Library, LibraryError
from ..model import AssetSettings, Sheet
from ..printer.backend import PrinterBackend, SimulatedPrinter
from ..printer.pool import MAX_PRIORITY, FixedPrinters, PrinterError, PrinterPool, UsbPrinters
from ..sheet import check_sheet, render_sheet
from .auth import COOKIE, LOGIN_DELAY_S, StaffSessions, client_ip

ID_COOKIE = "pixcut_id"  # the browser's secret owner key (renaming it would orphan everyone's images and drafts)
ID_COOKIE_MAX_AGE = 5 * 365 * 24 * 3600
_KEY_RE = re.compile(r"[0-9a-f]{32}")
_ID_RE = re.compile(r"[0-9a-f]{32}")  # asset / draft ids (uuid4 hex)

# Words the UI adds to names of copies and imports, in the user's language.
_LABEL = {"max_length": 20, "pattern": r"^[\w ()-]+$"}

# Settings that are not part of /api/admin/settings
OWN_ENDPOINT = {"pin_hash", "presets"}

log = logging.getLogger(__name__)
STATIC_DIR = Path(__file__).parent / "static"
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff", ".svg"}


class Changes:
    """Monotonic change counter for long-polling clients."""

    def __init__(self) -> None:
        self.n = 0
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._event: Optional[asyncio.Event] = None
        self._lock = threading.Lock()

    def bind(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        self._event = asyncio.Event()

    def bump(self) -> None:
        with self._lock:
            self.n += 1
        if self._loop and self._event and not self._loop.is_closed():
            try:
                self._loop.call_soon_threadsafe(self._event.set)
            except RuntimeError:  # loop closed meanwhile (shutdown)
                pass

    async def wait(self, since: int, timeout: float) -> int:
        if self.n > since or not self._event:
            return self.n
        try:
            while self.n <= since:
                self._event.clear()
                await asyncio.wait_for(self._event.wait(), timeout)
        except asyncio.TimeoutError:
            pass
        return self.n


class Studio:
    """Everything the API needs, wired together."""

    def __init__(self, cfg: ServerConfig, printers: Sequence[PrinterBackend] = ()):
        self.cfg = cfg
        data = Path(cfg.data_dir)
        data.mkdir(parents=True, exist_ok=True)
        self.db = Database(data / "pixcut.db")
        self.settings = SettingsStore(data / "settings.json")
        self.library = Library(self.db, data, lambda: self.settings.get().default_sticker_width_mm,
                               lambda: self.settings.get().default_cut_shape)
        self.drafts = Drafts(self.db, self.library)
        self.changes = Changes()
        if not printers and cfg.printer_backend == "simulator":
            printers = [SimulatedPrinter(cfg.simulator_print_s) for _ in range(cfg.simulator_printers)]
        source = FixedPrinters(printers) if printers else UsbPrinters(
            cfg.usb_vid, cfg.usb_pid, cfg.usb_auto_detect, cfg.run_log_dir)
        self.printers = PrinterPool(self.db, source, on_change=self.changes.bump)
        self.jobs = JobQueue(self.db, data, self.library, self.settings, self.printers, on_change=self.changes.bump)
        self.staff = StaffSessions(cfg.admin_hosts, self.settings.get)
        if cfg.cpu_workers:
            CPU.configure(cfg.cpu_workers)


class ScopedAssets:
    """The library as one viewer sees it: other browsers' private images do
    not exist. Used for every sheet operation a client asks for."""

    def __init__(self, library: Library, viewer: Viewer):
        self._lib = library
        self._viewer = viewer
        self._seen: Dict[str, bool] = {}

    def exists(self, asset_id: str) -> bool:
        if asset_id not in self._seen:
            a = self._lib.get(asset_id)
            self._seen[asset_id] = bool(a) and self._viewer.can_view_asset(a)
        return self._seen[asset_id]

    def _check(self, asset_id: str) -> None:
        if not self.exists(asset_id):
            raise KeyError(asset_id)

    def aspect(self, asset_id: str) -> float:
        self._check(asset_id)
        return self._lib.aspect(asset_id)

    def cutline(self, asset_id: str, width_mm: float):
        self._check(asset_id)
        return self._lib.cutline(asset_id, width_mm)

    def cut_settings(self, asset_id: str):
        self._check(asset_id)
        return self._lib.cut_settings(asset_id)

    def cut_settings_at(self, asset_id: str, width_mm: float):
        self._check(asset_id)
        return self._lib.cut_settings_at(asset_id, width_mm)

    def print_image(self, asset_id: str, width_px: int, height_px: int):
        self._check(asset_id)
        return self._lib.print_image(asset_id, width_px, height_px)


# ---------------------------------------------------------------------------
# Request bodies
# ---------------------------------------------------------------------------

class AssetPatch(BaseModel):
    name: Optional[str] = None
    folder: Optional[str] = None
    settings: Optional[AssetSettings] = None
    public: Optional[bool] = None  # kiosk only


class PreviewBody(BaseModel):
    settings: AssetSettings
    width_mm: Optional[float] = Field(default=None, gt=1, le=1000)


class FolderBody(BaseModel):
    path: str


class FolderRename(BaseModel):
    old: str
    new: str


class DraftCreate(BaseModel):
    name: str = "Untitled sheet"
    owner: str = ""
    sheet: Sheet = Field(default_factory=Sheet)


class DraftUpdate(BaseModel):
    version: int
    name: Optional[str] = None
    owner: Optional[str] = None
    sheet: Optional[Sheet] = None


class SheetBody(BaseModel):
    sheet: Sheet


class ArrangeBody(BaseModel):
    sheet: Sheet
    mode: Literal["arrange", "fill"] = "arrange"
    selection: List[str] = Field(default_factory=list)
    rotations: Literal["none", "90", "free"] = "90"
    time_budget_s: float = Field(default=4.0, ge=0.5, le=20)


class JobCreate(BaseModel):
    sheet: Sheet
    name: str = "Sticker sheet"
    owner: str = ""
    note: str = ""
    draft_id: Optional[str] = None


class RejectBody(BaseModel):
    reason: str = ""


class PrinterPatch(BaseModel):
    name: Optional[str] = Field(default=None, max_length=40)
    material: Optional[str] = None  # "auto", "any" or a media key
    priority: Optional[int] = Field(default=None, ge=0, le=MAX_PRIORITY)
    preset: Optional[str] = None  # id of the loaded material
    enabled: Optional[bool] = None


class PinBody(BaseModel):
    pin: str = Field(min_length=4, max_length=32)


class PinChange(BaseModel):
    old: str
    new: str = Field(min_length=4, max_length=32)


class ImportPaths(BaseModel):
    paths: List[str] = Field(max_length=500)
    folder: str = ""
    owner: str = ""


# ---------------------------------------------------------------------------
# App factory
# ---------------------------------------------------------------------------

def create_app(cfg: ServerConfig, printer: Optional[PrinterBackend] = None, start_worker: bool = True,
               printers: Sequence[PrinterBackend] = ()) -> FastAPI:
    studio = Studio(cfg, printers or ([printer] if printer else ()))

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        studio.changes.bind(asyncio.get_running_loop())
        if start_worker:
            studio.jobs.start()
        yield
        studio.jobs.stop(timeout=cfg.shutdown_print_wait_s)

    app = FastAPI(title="PixCut Studio", version=__version__, docs_url="/api/docs", openapi_url="/api/openapi.json",
                  lifespan=lifespan)
    app.state.studio = studio
    max_upload = cfg.max_upload_mb * 1024 * 1024

    # ------------------------------------------------------------------ identity
    @app.middleware("http")
    async def identity(request: Request, call_next):
        """Give every browser a random secret owner key (HttpOnly cookie)."""
        key = request.cookies.get(ID_COOKIE, "")
        fresh = not _KEY_RE.fullmatch(key)
        if fresh:
            key = secrets.token_hex(16)
        request.state.owner_key = key
        response = await call_next(request)
        if fresh and request.url.path.startswith("/api/"):
            response.set_cookie(ID_COOKIE, key, max_age=ID_COOKIE_MAX_AGE, httponly=True, samesite="lax", path="/")
        return response

    @app.exception_handler(CpuBusy)
    async def cpu_busy(_request: Request, exc: CpuBusy) -> JSONResponse:
        return JSONResponse(status_code=503, content={"detail": str(exc)}, headers={"Retry-After": "5"})

    def viewer(request: Request) -> Viewer:
        """Who is asking: their owner key, whether this is the kiosk or staff,
        and what the settings let them see."""
        return Viewer(key=request.state.owner_key, kiosk=studio.staff.is_kiosk(request),
                      staff=studio.staff.valid(request), policy=studio.settings.get().policy())

    def staff(request: Request) -> None:
        studio.staff.require(request)

    def asset_or_404(asset_id: str, v: Optional[Viewer] = None) -> Dict[str, Any]:
        """The asset, if this viewer may see it (404 otherwise: other
        browsers' private images are indistinguishable from missing ones)."""
        a = studio.library.get(asset_id) if _ID_RE.fullmatch(asset_id) else None
        if not a or (v is not None and not v.can_view_asset(a)):
            raise HTTPException(404, "image not found")
        return a

    def editable_asset(asset_id: str, v: Viewer) -> Dict[str, Any]:
        a = asset_or_404(asset_id, v)
        if not v.can_edit_asset(a):
            raise HTTPException(403, "shared images can only be changed at the kiosk; duplicate it to make your own copy")
        return a

    def draft_or_404(draft_id: str, v: Viewer) -> Dict[str, Any]:
        d = studio.drafts.get(draft_id) if _ID_RE.fullmatch(draft_id) else None
        if not d or not v.can_access_draft(d):
            raise HTTPException(404, "draft not found")
        return d

    def draft_out(d: Dict[str, Any], v: Viewer) -> Dict[str, Any]:
        out = {k: val for k, val in d.items() if k != "owner_key"}
        out["owner"] = v.draft_owner_label(d)
        out["mine"] = v.owns(d)
        return out

    def visible_sheet(sheet: Sheet, v: Viewer) -> ScopedAssets:
        return ScopedAssets(studio.library, v)

    async def read_upload(f: UploadFile) -> bytes:
        data = await f.read(max_upload + 1)
        if len(data) > max_upload:
            raise HTTPException(413, f"file too large (max {cfg.max_upload_mb} MB)")
        return data

    def bumped(result: Any) -> Any:
        studio.changes.bump()
        return result

    # ------------------------------------------------------------------ info
    def materials_out(s: StudioSettings) -> List[Dict[str, Any]]:
        """The materials to choose from for a sheet."""
        loaded = studio.printers.loaded_presets()
        return [{"id": id, "name": p.name, "loaded": id in loaded}
                for id, p in s.all_presets().items() if p.offered or id in loaded]

    @app.get("/api/info")
    def info(request: Request) -> Dict[str, Any]:
        v = viewer(request)
        s = studio.settings.get()
        return {
            "version": __version__,
            "license": "AGPL-3.0-or-later",
            "source_url": cfg.source_url,
            "title": s.kiosk_title,
            "media": [m.to_dict() for m in MEDIA.values()],
            "materials": materials_out(s),
            "edge_margin_mm": s.edge_margin_mm,
            "default_spacing_mm": s.default_spacing_mm,
            "default_sticker_width_mm": s.default_sticker_width_mm,
            "require_approval": s.needs_approval(v.kiosk),  # for jobs sent from this device
            "uploads_public": v.uploads_public,
            "sees_all_drafts": v.sees_all_drafts,
            "names_shared": "shared" in (s.queue_visibility, s.draft_visibility),
            "staff_idle_minutes": s.staff_idle_minutes,
            "printer_backend": studio.printers.source.name,
            "staff_host": studio.staff.is_staff_host(request),  # staff may log in here
            "kiosk": v.kiosk,
            "cpu": CPU.status(),
            "staff": v.staff,
            "pin_set": s.pin_hash is not None,
            "changes": studio.changes.n,
        }

    @app.get("/api/changes")
    async def changes(since: int = 0, timeout: float = Query(25.0, le=55)) -> Dict[str, int]:
        return {"changes": await studio.changes.wait(since, timeout)}

    # ------------------------------------------------------------------ folders
    def folder_writable(path: str, v: Viewer) -> None:
        """The kiosk manages every folder it sees; a browser only its own
        private folders (and shared ones, if every upload is shared), and only
        while everything in them is its own."""
        if v.kiosk and v.sees_all:
            return
        row = studio.library.folder_row(path)
        shared = row is not None and not row.get("owner_key")
        ok = (row is not None and v.owns(row)) or (shared and (v.kiosk or v.policy.upload_visibility == "shared"))
        if not ok or any(not v.can_edit_asset(a) for a in studio.library.assets_in_folder(path)):
            raise HTTPException(403, "only your own folders can be changed here")

    @app.get("/api/folders")
    def folders(request: Request) -> List[Dict[str, Any]]:
        return studio.library.folders(viewer(request))

    @app.post("/api/folders")
    def folder_create(request: Request, body: FolderBody) -> Dict[str, str]:
        v = viewer(request)
        try:
            studio.library.ensure_folder(body.path, v.folder_key)
        except LibraryError as exc:
            raise HTTPException(400, str(exc)) from None
        return bumped({"status": "ok"})

    @app.patch("/api/folders")
    def folder_rename(request: Request, body: FolderRename) -> Dict[str, str]:
        v = viewer(request)
        folder_writable(body.old, v)
        row = studio.library.folder_row(body.old)
        private = row is not None and v.owns(row)
        try:
            studio.library.rename_folder(body.old, body.new, v.key if private else "")
        except LibraryError as exc:
            raise HTTPException(400, str(exc)) from None
        return bumped({"status": "ok"})

    @app.delete("/api/folders")
    def folder_delete(request: Request, path: str) -> Dict[str, str]:
        folder_writable(path, viewer(request))
        try:
            studio.library.delete_folder(path)
        except LibraryError as exc:
            raise HTTPException(409, str(exc)) from None
        return bumped({"status": "ok"})

    # ------------------------------------------------------------------ assets
    @app.get("/api/assets")
    def assets(request: Request, folder: Optional[str] = None, recursive: bool = False,
               q: Optional[str] = None) -> List[Dict[str, Any]]:
        v = viewer(request)
        try:
            rows = studio.library.list(folder, recursive, q, viewer=v)
        except LibraryError as exc:
            raise HTTPException(400, str(exc)) from None
        return [studio.library.public(a, v) for a in rows]

    @app.post("/api/assets")
    async def upload(request: Request, files: List[UploadFile] = File(...), folder: str = Form(""),
                     owner: str = Form("")) -> List[Dict[str, Any]]:
        """By default uploads at the kiosk are shared; from any other device
        they are private to the uploading browser."""
        v = viewer(request)
        results = []
        for f in files[:100]:
            try:
                data = await read_upload(f)
                a, created = await asyncio.to_thread(
                    lambda: CPU.run(lambda: studio.library.add(f.filename or "image", data, folder, owner,
                                                               owner_key=v.key, public=v.uploads_public)))
                results.append({"file": f.filename, "ok": True, "created": created,
                                "asset": studio.library.public(a, v)})
            except (LibraryError, HTTPException) as exc:
                msg = exc.detail if isinstance(exc, HTTPException) else str(exc)
                results.append({"file": f.filename, "ok": False, "error": msg})
        studio.changes.bump()
        return results

    @app.get("/api/assets/{asset_id}")
    def asset(request: Request, asset_id: str) -> Dict[str, Any]:
        v = viewer(request)
        a = asset_or_404(asset_id, v)
        out = studio.library.public(a, v)
        out["background_mode"] = studio.library.resolved_background_mode(a)
        out["cut_source"] = studio.library.cut_source(a)
        return out

    @app.patch("/api/assets/{asset_id}")
    def asset_patch(request: Request, asset_id: str, body: AssetPatch) -> Dict[str, Any]:
        v = viewer(request)
        editable_asset(asset_id, v)
        if body.public is not None and not v.kiosk:
            raise HTTPException(403, "only the kiosk can share images with everyone")
        try:
            a = studio.library.update(asset_id, name=body.name, folder=body.folder,
                                      settings=body.settings.model_dump() if body.settings else None,
                                      public=body.public)
        except (LibraryError, ValueError) as exc:
            raise HTTPException(400, str(exc)) from None
        return bumped(studio.library.public(a, v))

    @app.delete("/api/assets/{asset_id}")
    def asset_delete(request: Request, asset_id: str, force: bool = False) -> Dict[str, Any]:
        v = viewer(request)
        editable_asset(asset_id, v)
        if studio.library.used_anywhere(asset_id) and not force:
            used = studio.library.usage(asset_id, v)
            others = studio.library.used_anywhere(asset_id) - len(used)
            raise HTTPException(409, {"message": "image is used in drafts", "drafts": used, "other_drafts": others})
        studio.library.delete(asset_id)
        return bumped({"status": "deleted"})

    @app.post("/api/assets/{asset_id}/duplicate")
    def asset_duplicate(request: Request, asset_id: str, owner: str = "",
                        copy_label: str = Query("copy", **_LABEL)) -> Dict[str, Any]:
        """A copy for the caller, shared or private like their uploads."""
        v = viewer(request)
        asset_or_404(asset_id, v)
        a = CPU.run(lambda: studio.library.duplicate(asset_id, owner, owner_key=v.key, public=v.uploads_public,
                                                      copy_label=copy_label))
        return bumped(studio.library.public(a, v))

    @app.get("/api/assets/{asset_id}/usage")
    def asset_usage(request: Request, asset_id: str) -> List[Dict[str, Any]]:
        v = viewer(request)
        asset_or_404(asset_id, v)
        return studio.library.usage(asset_id, v)

    def _webp(data: bytes, rev: Optional[int] = None) -> Response:
        # private: other browsers' images must not end up in a shared cache
        headers = {"Cache-Control": "private, max-age=31536000, immutable"} if rev else {"Cache-Control": "no-cache"}
        return Response(data, media_type="image/webp", headers=headers)

    @app.get("/api/assets/{asset_id}/thumb.webp")
    def asset_thumb(request: Request, asset_id: str, rev: Optional[int] = None) -> Response:
        a = asset_or_404(asset_id, viewer(request))
        return _webp(studio.library.thumbnail(a), rev)

    @app.get("/api/assets/{asset_id}/preview.webp")
    def asset_preview(request: Request, asset_id: str, rev: Optional[int] = None) -> Response:
        a = asset_or_404(asset_id, viewer(request))
        return _webp(studio.library.thumbnail(a, 1024), rev)

    @app.get("/api/assets/{asset_id}/source.webp")
    def asset_source(request: Request, asset_id: str) -> Response:
        a = asset_or_404(asset_id, viewer(request))
        return _webp(CPU.run(lambda: studio.library.original_preview(a)), a["revision"])

    @app.get("/api/assets/{asset_id}/original")
    def asset_original(request: Request, asset_id: str) -> FileResponse:
        a = asset_or_404(asset_id, viewer(request))
        return FileResponse(studio.library.original_path(a), filename=f"{a['name']}.{a['ext']}")

    @app.get("/api/assets/{asset_id}/cutline")
    def asset_cutline(request: Request, asset_id: str, width: float = Query(..., gt=1, le=1000)) -> Dict[str, Any]:
        a = asset_or_404(asset_id, viewer(request))
        return studio.library.cutline_svg_path(a, width)  # computes (in a CPU slot) only on a cache miss

    @app.post("/api/assets/{asset_id}/preview/background")
    def preview_background(request: Request, asset_id: str, body: PreviewBody) -> Response:
        a = asset_or_404(asset_id, viewer(request))
        try:
            return _webp(CPU.run(lambda: studio.library.preview_background(a, body.settings.model_dump())))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None

    @app.post("/api/assets/{asset_id}/preview/cutline")
    def preview_cutline(request: Request, asset_id: str, body: PreviewBody) -> Dict[str, Any]:
        a = asset_or_404(asset_id, viewer(request))
        width = body.width_mm or studio.library.default_width(a)
        try:
            return CPU.run(lambda: studio.library.preview_cutline(a, body.settings.model_dump(), width))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None

    @app.post("/api/assets/{asset_id}/cutfile")
    async def asset_cutfile(request: Request, asset_id: str, file: UploadFile = File(...)) -> Dict[str, Any]:
        v = viewer(request)
        editable_asset(asset_id, v)
        data = await read_upload(file)
        try:
            a = await asyncio.to_thread(lambda: CPU.run(lambda: studio.library.attach_cutfile(asset_id, data)))
        except LibraryError as exc:
            raise HTTPException(400, str(exc)) from None
        return bumped(studio.library.public(a, v))

    @app.delete("/api/assets/{asset_id}/cutfile")
    def asset_cutfile_delete(request: Request, asset_id: str) -> Dict[str, Any]:
        v = viewer(request)
        editable_asset(asset_id, v)
        return bumped(studio.library.public(studio.library.remove_cutfile(asset_id), v))

    # ------------------------------------------------------------------ removable media (kiosk only)
    def _removable_roots() -> List[Path]:
        return [Path(r) for r in cfg.removable_roots if Path(r).is_dir()]

    def _inside_roots(p: Path) -> bool:
        rp = p.resolve()
        return any(rp == r.resolve() or r.resolve() in rp.parents for r in _removable_roots())

    @app.get("/api/removable")
    def removable(request: Request, path: Optional[str] = None) -> Dict[str, Any]:
        if not studio.staff.is_kiosk(request):
            raise HTTPException(403, "USB import is only available at the kiosk")
        if path is None:
            mounts = []
            for root in _removable_roots():
                for child in sorted(root.iterdir()) if os.access(root, os.R_OK) else []:
                    # /run/media/<user>/<label> and /media/<user>/<label> have a user level
                    cands = [child]
                    if child.is_dir() and not os.path.ismount(child) and cfg.removable_require_mount:
                        try:
                            cands = [c for c in child.iterdir() if c.is_dir()]
                        except OSError:
                            cands = []
                    for c in cands:
                        if c.is_dir() and (os.path.ismount(c) or not cfg.removable_require_mount):
                            mounts.append({"name": c.name, "path": str(c)})
            return {"path": None, "entries": mounts}
        p = Path(path)
        if not _inside_roots(p) or not p.is_dir():
            raise HTTPException(400, "not a removable drive folder")
        entries = []
        try:
            for c in sorted(p.iterdir(), key=lambda c: (not c.is_dir(), c.name.lower())):
                if c.name.startswith("."):
                    continue
                if c.is_dir():
                    entries.append({"name": c.name, "path": str(c), "dir": True})
                elif c.suffix.lower() in IMAGE_EXTS:
                    entries.append({"name": c.name, "path": str(c), "dir": False, "size": c.stat().st_size})
        except OSError as exc:
            raise HTTPException(400, str(exc)) from None
        return {"path": str(p), "entries": entries[:2000]}

    @app.post("/api/removable/import")
    def removable_import(request: Request, body: ImportPaths) -> List[Dict[str, Any]]:
        if not studio.staff.is_kiosk(request):
            raise HTTPException(403, "USB import is only available at the kiosk")
        results = []
        for raw in body.paths:
            p = Path(raw)
            if not _inside_roots(p) or not p.is_file() or p.suffix.lower() not in IMAGE_EXTS:
                results.append({"file": p.name, "ok": False, "error": "not an image on a removable drive"})
                continue
            if p.stat().st_size > max_upload:
                results.append({"file": p.name, "ok": False, "error": "file too large"})
                continue
            try:
                v = viewer(request)
                a, created = CPU.run(lambda: studio.library.add(p.name, p.read_bytes(), body.folder, body.owner,
                                                                owner_key=v.key, public=v.uploads_public))
                results.append({"file": p.name, "ok": True, "created": created, "asset": studio.library.public(a, v)})
            except (LibraryError, OSError) as exc:
                results.append({"file": p.name, "ok": False, "error": str(exc)})
        return bumped(results)

    # ------------------------------------------------------------------ drafts
    # Drafts: a browser sees only its own (unless drafts are shared); the kiosk sees all of them.
    @app.get("/api/drafts")
    def drafts(request: Request, mine: bool = False) -> List[Dict[str, Any]]:
        v = viewer(request)
        return [studio.drafts.summary(d, v) for d in studio.drafts.list(v, mine_only=mine)]

    @app.post("/api/drafts")
    def draft_create(request: Request, body: DraftCreate) -> Dict[str, Any]:
        v = viewer(request)
        return bumped(draft_out(studio.drafts.create(body.name, body.owner, body.sheet, v.key), v))

    @app.get("/api/drafts/{draft_id}")
    def draft(request: Request, draft_id: str) -> Dict[str, Any]:
        v = viewer(request)
        return draft_out(draft_or_404(draft_id, v), v)

    @app.put("/api/drafts/{draft_id}")
    def draft_update(request: Request, draft_id: str, body: DraftUpdate) -> Dict[str, Any]:
        v = viewer(request)
        d = draft_or_404(draft_id, v)
        # the display name follows its owner; the kiosk editing someone's
        # draft doesn't relabel it
        owner = body.owner if v.owns(d) else None
        try:
            d = studio.drafts.update(draft_id, body.version, name=body.name, sheet=body.sheet, owner=owner)
        except KeyError:
            raise HTTPException(404, "draft not found") from None
        except DraftConflict as exc:
            return JSONResponse(status_code=409, content={"detail": str(exc), "current": draft_out(exc.current, v)})
        return bumped(draft_out(d, v))

    @app.delete("/api/drafts/{draft_id}")
    def draft_delete(request: Request, draft_id: str) -> Dict[str, str]:
        draft_or_404(draft_id, viewer(request))
        studio.drafts.delete(draft_id)
        return bumped({"status": "deleted"})

    @app.post("/api/drafts/{draft_id}/duplicate")
    def draft_duplicate(request: Request, draft_id: str, owner: str = "",
                        copy_label: str = Query("copy", **_LABEL)) -> Dict[str, Any]:
        v = viewer(request)
        draft_or_404(draft_id, v)
        return bumped(draft_out(studio.drafts.duplicate(draft_id, owner, v.key, copy_label), v))

    @app.get("/api/drafts/{draft_id}/export")
    def draft_export(request: Request, draft_id: str) -> Response:
        v = viewer(request)
        d = draft_or_404(draft_id, v)
        data = CPU.run(lambda: studio.drafts.export(draft_id, v))
        safe = "".join(c if c.isalnum() or c in "-_ " else "_" for c in d["name"]).strip() or "sheet"
        return Response(data, media_type="application/zip",
                        headers={"Content-Disposition": f'attachment; filename="{safe}.pixcut"'})

    @app.post("/api/drafts/import")
    async def draft_import(request: Request, file: UploadFile = File(...), owner: str = Form(""),
                           folder_label: str = Form("Imported", **_LABEL)) -> Dict[str, Any]:
        v = viewer(request)
        data = await read_upload(file)
        try:
            d = await asyncio.to_thread(lambda: CPU.run(lambda: studio.drafts.import_(data, owner, viewer=v,
                                                                                         folder_label=folder_label)))
        except (LibraryError, ValueError) as exc:
            raise HTTPException(400, str(exc)) from None
        return bumped(draft_out(d, v))

    # ------------------------------------------------------------------ sheet operations (stateless)
    @app.post("/api/sheet/check")
    def sheet_check(request: Request, body: SheetBody) -> Dict[str, Any]:
        s = studio.settings.get()
        prov = visible_sheet(body.sheet, viewer(request))
        issues = check_sheet(body.sheet, prov, s.edge_margin_mm, materials=s.all_presets())  # cutlines come from the cache
        return {"issues": [i.model_dump() for i in issues]}

    @app.post("/api/sheet/arrange")
    def sheet_arrange(request: Request, body: ArrangeBody) -> Dict[str, Any]:
        s = studio.settings.get()
        prov = visible_sheet(body.sheet, viewer(request))
        res = CPU.run(lambda: arrange(body.sheet, prov, mode=body.mode, selection=body.selection,
                                      rotations=body.rotations, edge_mm=s.edge_margin_mm,
                                      time_budget_s=body.time_budget_s))
        return {"sheet": res["sheet"].model_dump(), "placed": res["placed"], "unplaced": res["unplaced"],
                "added": res["added"]}

    @app.post("/api/sheet/render")
    def sheet_render(request: Request, body: SheetBody, cutlines: bool = True,
                     dpi: int = Query(150, ge=50, le=300)) -> Response:
        s = studio.settings.get()
        prov = visible_sheet(body.sheet, viewer(request))

        def run() -> bytes:
            img = render_sheet(body.sheet, prov, dpi=dpi, bleed_mm=s.bleed_mm, draw_cutlines=cutlines)
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=88)
            return buf.getvalue()

        return Response(CPU.run(run), media_type="image/jpeg")

    # ------------------------------------------------------------------ jobs
    @app.get("/api/jobs")
    def jobs(request: Request, active: bool = False) -> List[Dict[str, Any]]:
        v = viewer(request)
        return [studio.jobs.public(j, v) for j in studio.jobs.list(include_final=not active)]

    @app.post("/api/jobs")
    def job_create(request: Request, body: JobCreate) -> Dict[str, Any]:
        v = viewer(request)
        s = studio.settings.get()
        auto = not s.needs_approval(v.kiosk)
        prov = visible_sheet(body.sheet, v)
        if any(not prov.exists(p.asset_id) for p in body.sheet.placements):
            raise HTTPException(422, "Some stickers refer to images that were deleted.")
        if body.draft_id:
            d = studio.drafts.get(body.draft_id)
            if not d or not v.can_access_draft(d):
                body.draft_id = None
        try:
            j = CPU.run(lambda: studio.jobs.submit(body.sheet, name=body.name, owner=body.owner, note=body.note,
                                                   draft_id=body.draft_id, client=client_ip(request),
                                                   auto_approve=auto, owner_key=v.key))
        except JobError as exc:
            raise HTTPException(422, str(exc)) from None
        return studio.jobs.public(j, v)

    def job_or_404(job_id: str) -> Dict[str, Any]:
        j = studio.jobs.get(job_id)
        if not j:
            raise HTTPException(404, "job not found")
        return j

    @app.get("/api/jobs/{job_id}")
    def job(request: Request, job_id: str) -> Dict[str, Any]:
        return studio.jobs.public(job_or_404(job_id), viewer(request))

    @app.get("/api/jobs/{job_id}/preview.png")
    def job_preview(request: Request, job_id: str) -> FileResponse:
        v = viewer(request)
        j = job_or_404(job_id)
        if not v.sees_job(j):
            raise HTTPException(404, "no preview")
        try:
            return FileResponse(studio.jobs.file(job_id, "preview.png"), media_type="image/png")
        except KeyError:
            raise HTTPException(404, "no preview") from None

    @app.get("/api/jobs/{job_id}/files/{name}", dependencies=[Depends(staff)])
    def job_file(job_id: str, name: str) -> FileResponse:
        job_or_404(job_id)
        try:
            return FileResponse(studio.jobs.file(job_id, name), filename=f"{job_id[:8]}-{name}")
        except KeyError:
            raise HTTPException(404, "no such file") from None

    @app.post("/api/jobs/{job_id}/cancel")
    def job_cancel(request: Request, job_id: str) -> Dict[str, Any]:
        v = viewer(request)
        j = job_or_404(job_id)
        if not studio.staff.valid(request) and not v.owns(j):
            raise HTTPException(403, "only the submitter or staff can cancel this job")
        try:
            return studio.jobs.public(studio.jobs.cancel(job_id), v)
        except JobError as exc:
            raise HTTPException(409, str(exc)) from None

    @app.post("/api/jobs/{job_id}/approve", dependencies=[Depends(staff)])
    def job_approve(job_id: str) -> Dict[str, Any]:
        job_or_404(job_id)
        try:
            return studio.jobs.public(studio.jobs.approve(job_id))
        except JobError as exc:
            raise HTTPException(409, str(exc)) from None

    @app.post("/api/jobs/{job_id}/reject", dependencies=[Depends(staff)])
    def job_reject(job_id: str, body: RejectBody) -> Dict[str, Any]:
        job_or_404(job_id)
        try:
            return studio.jobs.public(studio.jobs.reject(job_id, body.reason))
        except JobError as exc:
            raise HTTPException(409, str(exc)) from None

    @app.post("/api/jobs/{job_id}/retry", dependencies=[Depends(staff)])
    def job_retry(job_id: str) -> Dict[str, Any]:
        job_or_404(job_id)
        try:
            return studio.jobs.public(studio.jobs.retry(job_id))
        except JobError as exc:
            raise HTTPException(409, str(exc)) from None

    @app.delete("/api/jobs/{job_id}", dependencies=[Depends(staff)])
    def job_delete(job_id: str) -> Dict[str, str]:
        job_or_404(job_id)
        try:
            studio.jobs.delete(job_id)
        except JobError as exc:
            raise HTTPException(409, str(exc)) from None
        return {"status": "deleted"}

    # ------------------------------------------------------------------ printers
    @app.get("/api/printers")
    def printers_status(request: Request) -> Dict[str, Any]:
        is_staff = studio.staff.valid(request)
        rows = studio.printers.list()
        return {"printers": [p.to_dict(is_staff) for p in rows], "error": studio.printers.error}

    @app.patch("/api/printers/{printer_id}", dependencies=[Depends(staff)])
    def printer_update(printer_id: str, body: PrinterPatch) -> Dict[str, str]:
        if body.preset is not None and body.preset not in studio.settings.get().all_presets():
            raise HTTPException(400, "material not found")
        try:
            studio.printers.update(printer_id, **body.model_dump(exclude_none=True))
        except KeyError:
            raise HTTPException(404, "printer not found") from None
        except PrinterError as exc:
            raise HTTPException(400, str(exc)) from None
        studio.jobs.wake()
        return {"status": "ok"}

    @app.delete("/api/printers/{printer_id}", dependencies=[Depends(staff)])
    def printer_forget(printer_id: str) -> Dict[str, str]:
        try:
            studio.printers.forget(printer_id)
        except KeyError:
            raise HTTPException(404, "printer not found") from None
        except PrinterError as exc:
            raise HTTPException(409, str(exc)) from None
        return {"status": "deleted"}

    # ------------------------------------------------------------------ materials (knife pressure presets)
    def _presets_out() -> Dict[str, Any]:
        s = studio.settings.get()
        return {"presets": s.presets_out(), "kp_max": s.kp_max}

    def _change_preset(change: Callable[[], None]) -> Dict[str, Any]:
        try:
            change()
        except KeyError:
            raise HTTPException(404, "material not found") from None
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        return bumped(_presets_out())

    @app.get("/api/admin/presets", dependencies=[Depends(staff)])
    def presets() -> Dict[str, Any]:
        return _presets_out()

    @app.post("/api/admin/presets", dependencies=[Depends(staff)])
    def preset_add(body: CutPreset) -> Dict[str, Any]:
        return _change_preset(lambda: studio.settings.save_preset(body))

    @app.put("/api/admin/presets/{preset_id}", dependencies=[Depends(staff)])
    def preset_change(preset_id: str, body: CutPreset) -> Dict[str, Any]:
        return _change_preset(lambda: studio.settings.save_preset(body, preset_id))

    @app.delete("/api/admin/presets/{preset_id}", dependencies=[Depends(staff)])
    def preset_remove(preset_id: str) -> Dict[str, Any]:
        """Delete a preset, or reset a built-in one."""
        users = [] if preset_id in BUILTIN_PRESETS else studio.printers.using_preset(preset_id)
        if users:
            raise HTTPException(409, f"This material is still loaded in: {', '.join(users)}")
        if preset_id not in BUILTIN_PRESETS and studio.jobs.waiting_for_preset(preset_id):
            raise HTTPException(409, "Jobs in the queue still need this material.")
        return _change_preset(lambda: studio.settings.remove_preset(preset_id))

    # ------------------------------------------------------------------ staff
    def _login_response(token: str) -> JSONResponse:
        resp = JSONResponse({"status": "ok"})
        # no max_age: a browser session cookie; the server ends the session (SESSION_TTL_S)
        resp.set_cookie(COOKIE, token, httponly=True, samesite="strict", path="/")
        return resp

    @app.post("/api/admin/setup")
    async def admin_setup(request: Request, body: PinBody) -> JSONResponse:
        if not studio.staff.is_kiosk(request):
            raise HTTPException(403, "Staff setup is only allowed from the kiosk itself")
        if studio.settings.get().pin_hash is not None:
            raise HTTPException(409, "PIN already set")
        studio.settings.update(pin_hash=hash_pin(body.pin))
        return _login_response(studio.staff.create())

    @app.post("/api/admin/login")
    async def admin_login(request: Request, body: PinBody) -> JSONResponse:
        if not studio.staff.is_staff_host(request):
            raise HTTPException(403, "Staff login is not allowed from this device")
        key = studio.staff.lockout_key(request)
        studio.staff.begin_attempt(key)
        await asyncio.sleep(LOGIN_DELAY_S)
        if not check_pin(body.pin, studio.settings.get().pin_hash):
            raise HTTPException(401, "Wrong PIN")
        studio.staff.clear_fails(key)
        return _login_response(studio.staff.create())

    @app.post("/api/admin/logout")
    def admin_logout(request: Request) -> JSONResponse:
        studio.staff.drop(request.cookies.get(COOKIE))
        resp = JSONResponse({"status": "ok"})
        resp.delete_cookie(COOKIE, path="/")
        return resp

    @app.post("/api/admin/pin", dependencies=[Depends(staff)])
    def admin_pin(body: PinChange) -> Dict[str, str]:
        if not check_pin(body.old, studio.settings.get().pin_hash):
            raise HTTPException(401, "Wrong PIN")
        studio.settings.update(pin_hash=hash_pin(body.new))
        return {"status": "ok"}

    @app.get("/api/admin/settings", dependencies=[Depends(staff)])
    def admin_settings() -> Dict[str, Any]:
        return studio.settings.get().model_dump(exclude=OWN_ENDPOINT)

    @app.put("/api/admin/settings", dependencies=[Depends(staff)])
    def admin_settings_put(body: Dict[str, Any]) -> Dict[str, Any]:
        body.pop("pin_hash", None)
        allowed = set(StudioSettings.model_fields) - OWN_ENDPOINT
        unknown = set(body) - allowed
        if unknown:
            raise HTTPException(400, f"unknown settings: {', '.join(sorted(unknown))}")
        try:
            s = studio.settings.update(**body)
        except ValidationError as exc:
            errors = exc.errors()
            own = len(errors) == 1 and errors[0].get("ctx", {}).get("error")  # one of our own messages: show just that
            raise HTTPException(400, str(own or exc)) from None
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        return bumped(s.model_dump(exclude=OWN_ENDPOINT))

    # ------------------------------------------------------------------ frontend
    if STATIC_DIR.is_dir() and (STATIC_DIR / "index.html").exists():
        app.mount("/assets", StaticFiles(directory=STATIC_DIR / "assets"), name="static-assets")

        @app.get("/{path:path}", include_in_schema=False)
        def spa(path: str) -> FileResponse:
            if path.startswith("api/"):
                raise HTTPException(404)
            f = (STATIC_DIR / path).resolve()
            if path and f.is_file() and STATIC_DIR.resolve() in f.parents:
                return FileResponse(f)
            return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})
    else:
        @app.get("/", include_in_schema=False)
        def no_frontend() -> Dict[str, str]:
            return {"message": "Frontend not built. Run `npm run build` in frontend/."}

    return app
