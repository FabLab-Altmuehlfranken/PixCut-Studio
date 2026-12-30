"""Sheet drafts: save, version-checked update, and portable export/import.

Export format (``.pixcut``): a zip containing

* ``pixcut.json``: ``{"format": "pixcut-draft", "version": 1, "name", "sheet",
  "assets": [{"id", "name", "folder", "ext", "settings", "has_cutfile"}]}``
* ``assets/<id>/original.<ext>`` and optionally ``assets/<id>/cutline.svg``
"""
from __future__ import annotations

import io
import json
import re
import uuid
import zipfile
from typing import Any, Dict, List, Optional

from .access import Viewer, or_kiosk
from .db import Database, now
from .library import Library, LibraryError, clean_name
from .model import Sheet

FORMAT = "pixcut-draft"
FORMAT_VERSION = 1
MAX_IMPORT_BYTES = 200 * 1024 * 1024
MAX_IMPORT_FILES = 600


class DraftConflict(Exception):
    def __init__(self, current: Dict[str, Any]):
        super().__init__("draft was changed by someone else")
        self.current = current


class Drafts:
    def __init__(self, db: Database, library: Library):
        self.db = db
        self.library = library

    def get(self, draft_id: str) -> Optional[Dict[str, Any]]:
        return self.db.one("SELECT * FROM drafts WHERE id=?", (draft_id,))

    def require(self, draft_id: str) -> Dict[str, Any]:
        d = self.get(draft_id)
        if not d:
            raise KeyError(draft_id)
        return d

    def list(self, viewer: Optional[Viewer] = None, mine_only: bool = False) -> List[Dict[str, Any]]:
        """Drafts the viewer may open: all of them at the kiosk (or only its
        own with ``mine_only``) or when drafts are shared, otherwise only the
        browser's own."""
        v = or_kiosk(viewer)
        sql = "SELECT * FROM drafts"
        args: tuple = ()
        if not v.sees_all_drafts or mine_only:
            sql += " WHERE owner_key=? AND owner_key!=''"
            args = (v.key,)
        sql += " ORDER BY updated_at DESC"
        return self.db.query(sql, args)

    def summary(self, d: Dict[str, Any], viewer: Optional[Viewer] = None) -> Dict[str, Any]:
        v = or_kiosk(viewer)
        sheet = d["sheet"]
        return {
            "id": d["id"],
            "name": d["name"],
            "owner": v.draft_owner_label(d),
            "mine": v.owns(d),
            "version": d["version"],
            "media": sheet.get("media"),
            "count": len(sheet.get("placements", [])),
            "created_at": d["created_at"],
            "updated_at": d["updated_at"],
        }

    def create(self, name: str, owner: str, sheet: Sheet, owner_key: str = "") -> Dict[str, Any]:
        draft_id = uuid.uuid4().hex
        self.db.insert("drafts", {
            "id": draft_id,
            "name": clean_name(name or "Untitled sheet"),
            "owner": owner[:64],
            "owner_key": owner_key,
            "sheet": sheet.model_dump(),
            "version": 1,
            "created_at": now(),
            "updated_at": now(),
        })
        return self.require(draft_id)

    def update(self, draft_id: str, version: int, *, name: Optional[str] = None,
               sheet: Optional[Sheet] = None, owner: Optional[str] = None) -> Dict[str, Any]:
        values: Dict[str, Any] = {"updated_at": now(), "version": version + 1}
        if name is not None:
            values["name"] = clean_name(name)
        if sheet is not None:
            values["sheet"] = sheet.model_dump()
        if owner is not None:
            values["owner"] = owner[:64]
        n = self.db.update("drafts", draft_id, values, "AND version=?", (version,))
        if n == 0:
            cur = self.get(draft_id)
            if cur is None:
                raise KeyError(draft_id)
            raise DraftConflict(cur)
        return self.require(draft_id)

    def delete(self, draft_id: str) -> None:
        self.db.execute("DELETE FROM drafts WHERE id=?", (draft_id,))

    def duplicate(self, draft_id: str, owner: str, owner_key: str = "", copy_label: str = "copy") -> Dict[str, Any]:
        d = self.require(draft_id)
        return self.create(f"{d['name']} {copy_label}", owner, Sheet.model_validate(d["sheet"]), owner_key)

    # ------------------------------------------------------------------ export / import
    def export(self, draft_id: str, viewer: Optional[Viewer] = None) -> bytes:
        v = or_kiosk(viewer)
        d = self.require(draft_id)
        sheet = Sheet.model_validate(d["sheet"])
        buf = io.BytesIO()
        assets = []
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as z:
            for asset_id in dict.fromkeys(p.asset_id for p in sheet.placements):
                a = self.library.get(asset_id)
                if not a or not v.can_view_asset(a):
                    continue
                assets.append({
                    "id": a["id"], "name": a["name"], "folder": a["folder"], "ext": a["ext"],
                    "settings": a["settings"], "has_cutfile": bool(a["has_cutfile"]),
                })
                z.write(self.library.original_path(a), f"assets/{a['id']}/original.{a['ext']}")
                if a["has_cutfile"]:
                    z.write(self.library.cutfile_path(a), f"assets/{a['id']}/cutline.svg")
            manifest = {
                "format": FORMAT,
                "version": FORMAT_VERSION,
                "name": d["name"],
                "sheet": sheet.model_dump(),
                "assets": assets,
            }
            z.writestr("pixcut.json", json.dumps(manifest, indent=2))
        return buf.getvalue()

    def import_(self, data: bytes, owner: str, folder: Optional[str] = None,
                viewer: Optional[Viewer] = None, folder_label: str = "Imported") -> Dict[str, Any]:
        """Import a .pixcut file. Its images become the importer's: shared
        or private like the importer's uploads.
        Identical images are reused only if the importer may see them."""
        v = or_kiosk(viewer)
        try:
            z = zipfile.ZipFile(io.BytesIO(data))
        except zipfile.BadZipFile:
            raise LibraryError("not a .pixcut file") from None
        with z:
            infos = z.infolist()
            if len(infos) > MAX_IMPORT_FILES or sum(i.file_size for i in infos) > MAX_IMPORT_BYTES:
                raise LibraryError("import file is too large")
            try:
                manifest = json.loads(z.read("pixcut.json"))
            except KeyError:
                raise LibraryError("missing pixcut.json") from None
            if manifest.get("format") != FORMAT or int(manifest.get("version", 0)) > FORMAT_VERSION:
                raise LibraryError("unsupported draft format")
            sheet = Sheet.model_validate(manifest["sheet"])
            name = clean_name(manifest.get("name") or "Imported sheet")
            target = folder if folder is not None else f"{folder_label}/{_safe_folder(name)}"
            id_map: Dict[str, str] = {}
            for meta in manifest.get("assets", []):
                old = str(meta.get("id", ""))
                ext = str(meta.get("ext", ""))
                if not re.fullmatch(r"[0-9a-f]{32}", old) or not re.fullmatch(r"[a-z]{2,4}", ext):
                    raise LibraryError("corrupt asset entry in import")
                original = z.read(f"assets/{old}/original.{ext}")
                existing = self._find_identical(original, meta.get("settings") or {}, v)
                if existing:
                    id_map[old] = existing["id"]
                    continue
                a, _ = self.library.add(f"{meta.get('name', 'image')}.{ext}", original, target, owner,
                                        meta.get("settings") or {}, dedupe=False,
                                        owner_key=v.key, public=v.uploads_public)
                if meta.get("has_cutfile"):
                    try:
                        self.library.attach_cutfile(a["id"], z.read(f"assets/{old}/cutline.svg"))
                    except KeyError:
                        pass
                id_map[old] = a["id"]
        placements = [p for p in sheet.placements if p.asset_id in id_map]
        for p in placements:
            p.asset_id = id_map[p.asset_id]
        sheet.placements = placements
        return self.create(name, owner, sheet, v.key)

    def _find_identical(self, data: bytes, settings: Dict[str, Any], viewer: Viewer) -> Optional[Dict[str, Any]]:
        import hashlib

        from .model import AssetSettings

        sha = hashlib.sha256(data).hexdigest()
        want = AssetSettings.model_validate(settings).model_dump()
        for a in self.db.query("SELECT * FROM assets WHERE sha256=?", (sha,)):
            if not viewer.can_view_asset(a):
                continue
            if AssetSettings.model_validate(a["settings"]).model_dump() == want and not a["has_cutfile"]:
                return a
        return None


def _safe_folder(name: str) -> str:
    s = re.sub(r"[/\\\x00-\x1f]", "_", name).strip() or "sheet"
    return s[:60]
