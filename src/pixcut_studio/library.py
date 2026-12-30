"""Image library: storage, processing caches and the sheet's AssetProvider."""
from __future__ import annotations

import hashlib
import io
import re
import shutil
import threading
import uuid
from collections import OrderedDict
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np
from PIL import Image
from shapely.geometry import Polygon
from shapely.geometry.base import BaseGeometry
from shapely import affinity

from .db import Database, now
from .geometry import imaging, svgsrc
from .access import Viewer, or_kiosk
from .cpu import CPU
from .geometry.cutline import CutSettings, compute_cutline, to_svg_path
from .model import AssetSettings

Image.MAX_IMAGE_PIXELS = 120_000_000  # decompression-bomb guard (PIL raises above 2x this)

RASTER_FORMATS = {"PNG": "png", "JPEG": "jpg", "WEBP": "webp", "GIF": "gif", "BMP": "bmp", "TIFF": "tif"}
WORK_MAX_PX = 4000  # longest side of the processing copy of an image
SVG_WORK_PX = 2000  # longest side when rasterising SVGs for tracing / previews
THUMB_PX = 320
PREVIEW_PX = 1024
NAME_MAX = 120
FOLDER_RE = re.compile(r"^[^/\\\x00]{1,64}(/[^/\\\x00]{1,64}){0,7}$")


class LibraryError(ValueError):
    pass


def clean_folder(folder: Optional[str]) -> str:
    if not folder:
        return ""
    parts = [p.strip() for p in folder.replace("\\", "/").split("/") if p.strip() and p.strip() not in (".", "..")]
    path = "/".join(parts)
    if path and not FOLDER_RE.match(path):
        raise LibraryError("invalid folder name")
    return path


def clean_name(name: str) -> str:
    name = re.sub(r"[\x00-\x1f]", "", name or "").strip()
    return (name or "image")[:NAME_MAX]


class _LRU:
    def __init__(self, size: int):
        self.size = size
        self._d: "OrderedDict[Any, Any]" = OrderedDict()
        self._lock = threading.Lock()
        self._key_locks: Dict[Any, threading.Lock] = {}

    def get_or(self, key: Any, fn: Callable[[], Any]) -> Any:
        with self._lock:
            if key in self._d:
                self._d.move_to_end(key)
                return self._d[key]
            klock = self._key_locks.setdefault(key, threading.Lock())
        # Take the CPU slot *before* the key lock: whoever holds a key lock is
        # then always computing, never waiting for a slot, so threads that
        # hold slots and wait on a key cannot deadlock against it.
        with CPU.slot(), klock:  # compute each key once even under concurrent requests
            with self._lock:
                if key in self._d:
                    return self._d[key]
            val = fn()
            with self._lock:
                self._d[key] = val
                self._d.move_to_end(key)
                while len(self._d) > self.size:
                    self._d.popitem(last=False)
                self._key_locks.pop(key, None)
            return val


class Library:
    def __init__(self, db: Database, data_dir: Path, default_width_mm: Callable[[], float],
                 default_cut_shape: Callable[[], str] = lambda: "contour"):
        self.db = db
        self.root = data_dir / "assets"
        self.cache_dir = data_dir / "cache"
        self.root.mkdir(parents=True, exist_ok=True)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._default_width = default_width_mm
        self._default_cut_shape = default_cut_shape
        self._work = _LRU(24)  # (id, rev) -> work RGBA image (before background removal)
        self._processed = _LRU(24)  # (id, rev) -> RGBA after background removal
        self._masks = _LRU(64)
        self._cuts = _LRU(512)  # (id, rev, width) -> geometry
        self._filecuts = _LRU(64)

    # ------------------------------------------------------------------ records
    def get(self, asset_id: str) -> Optional[Dict[str, Any]]:
        return self.db.one("SELECT * FROM assets WHERE id=?", (asset_id,))

    def require(self, asset_id: str) -> Dict[str, Any]:
        a = self.get(asset_id)
        if not a:
            raise KeyError(asset_id)
        return a

    def list(self, folder: Optional[str] = None, recursive: bool = False, q: Optional[str] = None,
             viewer: Optional[Viewer] = None) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM assets"
        where, args = [], []
        if viewer is not None and not viewer.sees_all:
            where.append("(public=1 OR (owner_key=? AND owner_key!=''))")
            args.append(viewer.key)
        if folder is not None:
            f = clean_folder(folder)
            if recursive and f:
                where.append("(folder=? OR folder LIKE ?)")
                args += [f, f + "/%"]
            elif not recursive:
                where.append("folder=?")
                args.append(f)
        if q:
            where.append("name LIKE ?")
            args.append(f"%{q}%")
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY folder, name COLLATE NOCASE"
        return self.db.query(sql, tuple(args))

    def public(self, a: Dict[str, Any], viewer: Optional[Viewer] = None) -> Dict[str, Any]:
        v = or_kiosk(viewer)
        settings = AssetSettings.model_validate(a["settings"])
        return {
            "id": a["id"],
            "name": a["name"],
            "folder": a["folder"],
            "kind": a["kind"],
            "ext": a["ext"],
            "size_bytes": a["size_bytes"],
            "width_px": a["width_px"],
            "height_px": a["height_px"],
            "aspect": a["height_px"] / a["width_px"],
            "natural_width_mm": a["natural_width_mm"],
            "default_width_mm": self.default_width(a),
            "has_cutfile": bool(a["has_cutfile"]),
            "file_cut": self.has_file_cut(a),
            "settings": settings.model_dump(),
            "revision": a["revision"],
            "owner": v.owner_label(a),
            "public": bool(a.get("public", 1)),
            "mine": v.owns(a),
            "editable": v.can_edit_asset(a),
            "created_at": a["created_at"],
            "updated_at": a["updated_at"],
        }

    def default_width(self, a: Dict[str, Any]) -> float:
        s = AssetSettings.model_validate(a["settings"])
        if s.default_width_mm:
            return s.default_width_mm
        w = a["natural_width_mm"] or self._default_width()
        aspect = a["height_px"] / a["width_px"]
        # keep new stickers within a comfortable size on a 4x7" sheet
        w = min(w, 90.0, 160.0 / aspect)
        return round(max(w, 5.0), 1)

    # ------------------------------------------------------------------ files
    def dir(self, asset_id: str) -> Path:
        if not re.fullmatch(r"[0-9a-f]{32}", asset_id):
            raise KeyError(asset_id)
        return self.root / asset_id

    def original_path(self, a: Dict[str, Any]) -> Path:
        return self.dir(a["id"]) / f"original.{a['ext']}"

    def cutfile_path(self, a: Dict[str, Any]) -> Path:
        return self.dir(a["id"]) / "cutline.svg"

    # ------------------------------------------------------------------ import
    def add(self, filename: str, data: bytes, folder: str = "", owner: str = "",
            settings: Optional[Dict[str, Any]] = None, dedupe: bool = True, *,
            owner_key: str = "", public: bool = True) -> Tuple[Dict[str, Any], bool]:
        """Store a new image. Returns (asset, created); a duplicate in the same
        folder and of the same visibility (and, if private, the same owner)
        returns the existing asset, never someone else's private one. Without
        ``settings`` (a plain upload) the default cutline shape applies; it is
        stored with the image, so changing the default later leaves it alone."""
        folder = clean_folder(folder)
        sha = hashlib.sha256(data).hexdigest()
        if dedupe:
            if public:
                existing = self.db.one("SELECT * FROM assets WHERE sha256=? AND folder=? AND public=1", (sha, folder))
            else:
                existing = self.db.one("SELECT * FROM assets WHERE sha256=? AND folder=? AND public=0 AND owner_key=?",
                                       (sha, folder, owner_key))
            if existing:
                return existing, False
        kind, ext, w_px, h_px, natural = _probe(data, filename)
        asset_id = uuid.uuid4().hex
        d = self.dir(asset_id)
        d.mkdir(parents=True)
        (d / f"original.{ext}").write_bytes(data)
        if settings is None:
            shape = self._default_cut_shape()
            settings = {} if shape == "contour" else {"cut": {"shape": shape}}
        st = AssetSettings.model_validate(settings)
        record = {
            "id": asset_id,
            "name": clean_name(Path(filename).stem),
            "folder": folder,
            "kind": kind,
            "ext": ext,
            "sha256": sha,
            "size_bytes": len(data),
            "width_px": w_px,
            "height_px": h_px,
            "natural_width_mm": natural,
            "has_cutfile": 0,
            "settings": st.model_dump(),
            "owner": owner[:64],
            "owner_key": owner_key,
            "public": 1 if public else 0,
            "created_at": now(),
            "updated_at": now(),
            "revision": 1,
        }
        self.db.insert("assets", record)
        if folder:
            self.ensure_folder(folder, "" if public else owner_key)
        return self.require(asset_id), True

    def duplicate(self, asset_id: str, owner: str = "", *, owner_key: str = "", public: bool = True,
                  copy_label: str = "copy") -> Dict[str, Any]:
        a = self.require(asset_id)
        data = self.original_path(a).read_bytes()
        new, _ = self.add(f"{a['name']} {copy_label}.{a['ext']}", data, a["folder"], owner, a["settings"], dedupe=False,
                          owner_key=owner_key, public=public)
        if a["has_cutfile"]:
            self.attach_cutfile(new["id"], self.cutfile_path(a).read_bytes())
        return self.require(new["id"])

    # ------------------------------------------------------------------ edits
    def update(self, asset_id: str, *, name: Optional[str] = None, folder: Optional[str] = None,
               settings: Optional[Dict[str, Any]] = None, public: Optional[bool] = None) -> Dict[str, Any]:
        a = self.require(asset_id)
        values: Dict[str, Any] = {"updated_at": now()}
        if public is not None:
            values["public"] = 1 if public else 0
        if name is not None:
            values["name"] = clean_name(name)
        if folder is not None:
            values["folder"] = clean_folder(folder)
            if values["folder"]:
                self.ensure_folder(values["folder"], "" if a.get("public") else a.get("owner_key", ""))
        if settings is not None:
            st = AssetSettings.model_validate(settings)
            # validate nested dicts eagerly so bad input fails here, not at print time
            imaging.BackgroundSettings.from_dict(st.background)
            CutSettings.from_dict(st.cut)
            values["settings"] = st.model_dump()
            values["revision"] = a["revision"] + 1
        self.db.update("assets", asset_id, values)
        return self.require(asset_id)

    def attach_cutfile(self, asset_id: str, svg: bytes) -> Dict[str, Any]:
        """Attach an SVG whose document frame matches the image; all its
        closed paths become the cutline (e.g. the reference meow.jpg/meow.svg pair)."""
        a = self.require(asset_id)
        try:
            cut = svgsrc.svg_cut_geometry(_mark_all(svg))
        except Exception as exc:
            raise LibraryError(f"could not read SVG: {exc}") from None
        if cut.kiss.is_empty:
            raise LibraryError("the SVG contains no closed paths to use as a cutline")
        self.cutfile_path(a).write_bytes(svg)
        self.db.update("assets", asset_id, {"has_cutfile": 1, "revision": a["revision"] + 1, "updated_at": now()})
        return self.require(asset_id)

    def remove_cutfile(self, asset_id: str) -> Dict[str, Any]:
        a = self.require(asset_id)
        self.cutfile_path(a).unlink(missing_ok=True)
        self.db.update("assets", asset_id, {"has_cutfile": 0, "revision": a["revision"] + 1, "updated_at": now()})
        return self.require(asset_id)

    def delete(self, asset_id: str) -> None:
        a = self.require(asset_id)
        self.db.execute("DELETE FROM assets WHERE id=?", (asset_id,))
        shutil.rmtree(self.dir(a["id"]), ignore_errors=True)
        shutil.rmtree(self.cache_dir / a["id"], ignore_errors=True)

    def usage(self, asset_id: str, viewer: Optional[Viewer] = None) -> List[Dict[str, Any]]:
        """Drafts that use the image: all of them for internal use, but a
        viewer only learns about (and counts) the drafts it may open."""
        v = or_kiosk(viewer)
        rows = self.db.query("SELECT id, name, owner, owner_key FROM drafts WHERE sheet LIKE ?", (f'%"{asset_id}"%',))
        return [{"id": r["id"], "name": r["name"], "owner": v.draft_owner_label(r)} for r in rows if v.can_access_draft(r)]

    def used_anywhere(self, asset_id: str) -> int:
        row = self.db.one("SELECT COUNT(*) AS n FROM drafts WHERE sheet LIKE ?", (f'%"{asset_id}"%',))
        return int(row["n"]) if row else 0

    # ------------------------------------------------------------------ folders
    def ensure_folder(self, folder: str, owner_key: str = "") -> None:
        """Create the folder (and parents). ``owner_key`` "" = a shared
        (kiosk) folder; otherwise only that browser sees it while empty."""
        folder = clean_folder(folder)
        parts = folder.split("/")
        for i in range(1, len(parts) + 1):
            self.db.execute("INSERT OR IGNORE INTO folders (path, created_at, owner_key) VALUES (?, ?, ?)",
                            ("/".join(parts[:i]), now(), owner_key))

    def folder_row(self, folder: str) -> Optional[Dict[str, Any]]:
        return self.db.one("SELECT * FROM folders WHERE path=?", (clean_folder(folder),))

    def folders(self, viewer: Optional[Viewer] = None) -> List[Dict[str, Any]]:
        v = or_kiosk(viewer)
        if v.sees_all:
            rows = self.db.query("SELECT path FROM folders")
        else:
            rows = self.db.query("SELECT path FROM folders WHERE owner_key='' OR owner_key=?", (v.key,))
        paths = {r["path"] for r in rows}
        counts: Dict[str, int] = {}
        for a in self.list(viewer=v):
            counts[a["folder"]] = counts.get(a["folder"], 0) + 1
            if a["folder"]:
                parts = a["folder"].split("/")
                paths.update("/".join(parts[:i]) for i in range(1, len(parts) + 1))
        return [{"path": p, "count": counts.get(p, 0)} for p in sorted(paths, key=str.lower)]

    def assets_in_folder(self, folder: str) -> List[Dict[str, Any]]:
        folder = clean_folder(folder)
        return self.db.query("SELECT * FROM assets WHERE folder=? OR folder LIKE ?", (folder, folder + "/%"))

    def rename_folder(self, old: str, new: str, owner_key: str = "") -> None:
        old, new = clean_folder(old), clean_folder(new)
        if not old or not new:
            raise LibraryError("folder name required")
        with self.db.tx() as c:
            for row in c.execute("SELECT path FROM folders WHERE path=? OR path LIKE ?", (old, old + "/%")).fetchall():
                p = row["path"]
                c.execute("UPDATE OR IGNORE folders SET path=? WHERE path=?", (new + p[len(old):], p))
            c.execute("DELETE FROM folders WHERE path=? OR path LIKE ?", (old, old + "/%"))
            for row in c.execute("SELECT id, folder FROM assets WHERE folder=? OR folder LIKE ?", (old, old + "/%")).fetchall():
                c.execute("UPDATE assets SET folder=? WHERE id=?", (new + row["folder"][len(old):], row["id"]))
        self.ensure_folder(new, owner_key)  # new parents stay private to a private folder's owner

    def delete_folder(self, folder: str) -> None:
        folder = clean_folder(folder)
        n = self.db.one("SELECT COUNT(*) AS n FROM assets WHERE folder=? OR folder LIKE ?", (folder, folder + "/%"))
        if n and n["n"]:
            raise LibraryError("folder is not empty")
        self.db.execute("DELETE FROM folders WHERE path=? OR path LIKE ?", (folder, folder + "/%"))

    # ------------------------------------------------------------------ processing
    def _settings(self, a: Dict[str, Any]) -> AssetSettings:
        return AssetSettings.model_validate(a["settings"])

    def work_image(self, a: Dict[str, Any]) -> Image.Image:
        """The image as loaded (SVG rasterised), before background removal."""

        def load() -> Image.Image:
            data = self.original_path(a).read_bytes()
            if a["kind"] == "svg":
                aspect = a["height_px"] / a["width_px"]
                w = SVG_WORK_PX if aspect <= 1 else max(1, round(SVG_WORK_PX / aspect))
                return svgsrc.render_svg(data, w)
            img = imaging.load_raster(data)
            if max(img.size) > WORK_MAX_PX:
                img.thumbnail((WORK_MAX_PX, WORK_MAX_PX), Image.LANCZOS)
            return img

        return self._work.get_or((a["id"], a["sha256"]), load)

    def processed(self, a: Dict[str, Any]) -> Image.Image:
        def run() -> Image.Image:
            st = self._settings(a)
            bg = imaging.BackgroundSettings.from_dict(st.background)
            if a["kind"] == "svg" and bg.mode == "auto":
                bg.mode = "alpha"
            cache = self.cache_dir / a["id"] / f"processed-{a['revision']}.png"
            if cache.exists():
                return Image.open(cache).convert("RGBA")
            out = imaging.remove_background(self.work_image(a), bg)
            cache.parent.mkdir(parents=True, exist_ok=True)
            out.save(cache, format="PNG", compress_level=1)
            return out

        return self._processed.get_or((a["id"], a["revision"]), run)

    def resolved_background_mode(self, a: Dict[str, Any]) -> str:
        st = self._settings(a)
        bg = imaging.BackgroundSettings.from_dict(st.background)
        if a["kind"] == "svg" and bg.mode == "auto":
            return "alpha"
        return imaging.resolved_mode(self.work_image(a), bg)

    def mask(self, a: Dict[str, Any]) -> np.ndarray:
        def run() -> np.ndarray:
            st = self._settings(a)
            bg = imaging.BackgroundSettings.from_dict(st.background)
            return imaging.content_mask(self.processed(a), bg.alpha_threshold)

        return self._masks.get_or((a["id"], a["revision"]), run)

    def has_file_cut(self, a: Dict[str, Any]) -> bool:
        if a["has_cutfile"]:
            return True
        if a["kind"] != "svg":
            return False
        return not self._file_cut(a).is_empty

    def _file_cut(self, a: Dict[str, Any]) -> BaseGeometry:
        """Embedded/attached cutline, normalised to a unit-width image frame."""

        def run() -> BaseGeometry:
            if a["has_cutfile"]:
                data = _mark_all(self.cutfile_path(a).read_bytes())
            elif a["kind"] == "svg":
                data = self.original_path(a).read_bytes()
            else:
                return Polygon()
            cut = svgsrc.svg_cut_geometry(data)
            info = svgsrc.svg_info(data)
            geom = cut.kiss
            if geom.is_empty:
                return geom
            # document px -> unit width (aspect preserved by the document size)
            return affinity.scale(geom, 1.0 / info.width_px, 1.0 / info.width_px, origin=(0, 0))

        return self._filecuts.get_or((a["id"], a["revision"]), run)

    def cut_source(self, a: Dict[str, Any]) -> str:
        st = self._settings(a)
        if st.cut_source == "trace":
            return "trace"
        if self.has_file_cut(a):
            return "file"
        return "trace" if st.cut_source == "auto" else "none"

    def cutline_for(self, a: Dict[str, Any], width_mm: float) -> BaseGeometry:
        width_mm = round(float(width_mm), 1)
        ref = self.default_width(a)

        def run() -> BaseGeometry:
            st = self._settings(a)
            cs = CutSettings.from_dict(st.cut).for_width(width_mm, ref)
            aspect = a["height_px"] / a["width_px"]
            size = (width_mm, width_mm * aspect)
            if cs.shape == "none":
                return Polygon()
            src = self.cut_source(a)
            if src == "file":
                return affinity.scale(self._file_cut(a), width_mm, width_mm, origin=(0, 0))
            if src == "none":
                return Polygon()
            return compute_cutline(self.mask(a), size, cs)

        return self._cuts.get_or((a["id"], a["revision"], width_mm, ref), run)

    # ------------------------------------------------------------------ images for the UI
    def thumbnail(self, a: Dict[str, Any], size: int = THUMB_PX) -> bytes:
        name = "thumb" if size == THUMB_PX else "preview"
        cache = self.cache_dir / a["id"] / f"{name}-{a['revision']}.webp"
        if cache.exists():
            return cache.read_bytes()  # cached: no CPU slot needed
        with CPU.slot():
            return self._make_thumbnail(a, size, cache)

    def _make_thumbnail(self, a: Dict[str, Any], size: int, cache: Path) -> bytes:
        img = self.processed(a).copy()
        img.thumbnail((size, size), Image.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="WEBP", quality=88, method=4)
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_bytes(buf.getvalue())
        return buf.getvalue()

    def original_preview(self, a: Dict[str, Any], size: int = PREVIEW_PX) -> bytes:
        """The unprocessed image (for the background-removal editor)."""
        img = self.work_image(a).copy()
        img.thumbnail((size, size), Image.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="WEBP", quality=88, method=4)
        return buf.getvalue()

    def cutline_svg_path(self, a: Dict[str, Any], width_mm: float) -> Dict[str, Any]:
        geom = self.cutline_for(a, width_mm)
        b = geom.bounds if not geom.is_empty else None
        return {
            "width_mm": round(float(width_mm), 1),
            "path": to_svg_path(geom),
            "bounds": [round(v, 3) for v in b] if b else None,
            "source": self.cut_source(a),
        }

    # ------------------------------------------------------------------ live previews (unsaved settings)
    def _preview_processed(self, a: Dict[str, Any], st: AssetSettings) -> Image.Image:
        bg = imaging.BackgroundSettings.from_dict(st.background)
        if a["kind"] == "svg" and bg.mode == "auto":
            bg.mode = "alpha"
        key = ("pp", a["id"], a["sha256"], repr(sorted(bg.to_dict().items())))

        def run() -> Image.Image:
            work = self.work_image(a).copy()
            work.thumbnail((1500, 1500), Image.LANCZOS)
            return imaging.remove_background(work, bg)

        return self._processed.get_or(key, run)

    def preview_background(self, a: Dict[str, Any], settings: Dict[str, Any]) -> bytes:
        st = AssetSettings.model_validate(settings)
        img = self._preview_processed(a, st).copy()
        img.thumbnail((PREVIEW_PX, PREVIEW_PX), Image.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="WEBP", quality=85, method=3)
        return buf.getvalue()

    def preview_cutline(self, a: Dict[str, Any], settings: Dict[str, Any], width_mm: float) -> Dict[str, Any]:
        st = AssetSettings.model_validate(settings)
        width_mm = round(float(width_mm), 1)
        ref = self.default_width({**a, "settings": st.model_dump()})
        cs = CutSettings.from_dict(st.cut).for_width(width_mm, ref)
        size = (width_mm, width_mm * a["height_px"] / a["width_px"])
        if cs.shape == "none":
            geom, src = Polygon(), "none"
        elif st.cut_source != "trace" and self.has_file_cut(a):
            geom, src = affinity.scale(self._file_cut(a), width_mm, width_mm, origin=(0, 0)), "file"
        elif st.cut_source == "file":
            geom, src = Polygon(), "none"
        else:
            bg = imaging.BackgroundSettings.from_dict(st.background)
            key = ("pc", a["id"], a["sha256"], repr(sorted(bg.to_dict().items())), repr(sorted(cs.to_dict().items())), width_mm)
            mask = imaging.content_mask(self._preview_processed(a, st), bg.alpha_threshold)
            geom = self._cuts.get_or(key, lambda: compute_cutline(mask, size, cs))
            src = "trace"
        b = geom.bounds if not geom.is_empty else None
        return {"width_mm": width_mm, "path": to_svg_path(geom), "bounds": [round(v, 3) for v in b] if b else None,
                "source": src}

    # ------------------------------------------------------------------ AssetProvider
    def exists(self, asset_id: str) -> bool:
        try:
            return self.get(asset_id) is not None
        except KeyError:
            return False

    def aspect(self, asset_id: str) -> float:
        a = self.require(asset_id)
        return a["height_px"] / a["width_px"]

    def cutline(self, asset_id: str, width_mm: float) -> BaseGeometry:
        return self.cutline_for(self.require(asset_id), width_mm)

    def cut_settings(self, asset_id: str) -> CutSettings:
        return CutSettings.from_dict(self._settings(self.require(asset_id)).cut)

    def cut_settings_at(self, asset_id: str, width_mm: float) -> CutSettings:
        a = self.require(asset_id)
        return CutSettings.from_dict(self._settings(a).cut).for_width(width_mm, self.default_width(a))

    def print_image(self, asset_id: str, width_px: int, height_px: int) -> Image.Image:
        a = self.require(asset_id)
        if a["kind"] == "svg":
            st = self._settings(a)
            bg = imaging.BackgroundSettings.from_dict(st.background)
            img = svgsrc.render_svg(self.original_path(a).read_bytes(), width_px)
            if bg.mode not in ("auto", "alpha", "none"):
                img = imaging.remove_background(img, bg)
            if img.size != (width_px, height_px):
                img = img.resize((width_px, height_px), Image.LANCZOS)
            return img
        return self.processed(a).resize((width_px, height_px), Image.LANCZOS)


def _mark_all(svg: bytes) -> bytes:
    """Treat every shape of an attached cut file as cut geometry."""
    import xml.etree.ElementTree as ET

    root = svgsrc._parse(svg)
    root.set("id", "pixcut-cut")
    return ET.tostring(root)


def _probe(data: bytes, filename: str) -> Tuple[str, str, int, int, Optional[float]]:
    """Identify an upload by content. Returns (kind, ext, w_px, h_px, natural_width_mm)."""
    head = data[:2048].lstrip()
    lower_name = filename.lower()
    if head.startswith(b"<") and (b"<svg" in data[:65536] or lower_name.endswith(".svg")):
        try:
            info = svgsrc.svg_info(data)
        except Exception as exc:
            raise LibraryError(f"could not read SVG: {exc}") from None
        aspect = info.height_px / info.width_px
        w_px = 1000
        return "svg", "svg", w_px, max(1, round(w_px * aspect)), (info.width_mm if info.physical else None)
    try:
        with Image.open(io.BytesIO(data)) as img:
            fmt = img.format
            img.verify()
    except Image.DecompressionBombError:
        raise LibraryError("image is too large") from None
    except Exception:
        raise LibraryError("unsupported file type (use PNG, JPEG, WebP, GIF, BMP, TIFF or SVG)") from None
    if fmt not in RASTER_FORMATS:
        raise LibraryError(f"unsupported image format {fmt}")
    img = imaging.load_raster(data)  # applies EXIF rotation
    w, h = img.size
    dpi = imaging.image_dpi(data)
    natural = round(w / dpi * 25.4, 2) if dpi else None
    return "raster", RASTER_FORMATS[fmt], w, h, natural
