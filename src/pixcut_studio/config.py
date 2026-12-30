"""Server configuration.

Two layers:
* ``ServerConfig``, deployment settings from a JSON file or CLI flags (bind
  address, data directory, which hosts may approve and print, printer backend).
* ``StudioSettings``, operational settings that staff change from the admin
  page (knife pressure presets, margins, who sees what, approval, staff access, PIN).
  Persisted in the data dir.
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import os
import secrets
import threading
import uuid
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

from .access import DraftVisibility, Policy, QueueVisibility, UploadVisibility
from .geometry.cutline import CutShape


class ServerConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8000
    data_dir: Path = Path("data")
    # Addresses/networks that count as "the kiosk" (by default only the machine
    # itself): trusted without a PIN to manage shared images, and always allowed
    # to log in as staff. Staff access from more devices is a staff setting
    # (StudioSettings.staff_access), which does not make them the kiosk.
    admin_hosts: List[str] = Field(default_factory=lambda: ["127.0.0.1", "::1"])
    printer_backend: Literal["usb", "simulator"] = "usb"
    simulator_print_s: float = Field(default=6.0, ge=0, le=3600)  # how long a simulated print takes
    simulator_printers: int = Field(default=1, ge=1, le=8)
    usb_vid: Optional[int] = None  # only use printers with these IDs
    usb_pid: Optional[int] = None
    usb_auto_detect: bool = True
    # Mount roots scanned for USB sticks in the import dialog.
    removable_roots: List[str] = Field(default_factory=lambda: ["/media", "/run/media", "/mnt"])
    # Only list mounted drives below the roots. Turn off to offer plain folders (e.g. a network share).
    removable_require_mount: bool = True
    max_upload_mb: int = 40
    # On shutdown (updates, reboots) let a running print finish for up to this
    # long. The systemd unit's TimeoutStopSec must be longer.
    shutdown_print_wait_s: float = Field(default=900, ge=0, le=3600)
    # Heavy image work (cutlines, previews, auto-arrange, print rendering) runs
    # at most this many computations at once; the rest wait in line.
    # Default: CPU cores - 1 (one core stays free for the kiosk browser).
    cpu_workers: Optional[int] = Field(default=None, ge=1, le=64)
    run_log_dir: Optional[Path] = None  # protocol logs for printer sessions
    # Where users can get the source code (shown under "About"). The AGPL
    # requires this to point at the code you actually run: if you change
    # PixCut Studio and let others use it, publish your version and put its
    # address here.
    source_url: str = "https://github.com/FabLab-Altmuehlfranken/PixCut-Studio"

    @classmethod
    def load(cls, path: Optional[Path]) -> "ServerConfig":
        if path and path.exists():
            return cls.model_validate_json(path.read_text())
        return cls()


class CutPreset(BaseModel):
    """A sticker material with its knife pressures. A sheet is made for one
    material, and every printer has one loaded."""
    name: str = Field(min_length=1, max_length=40)
    kp: int = Field(ge=1, le=60)  # kiss cut: through the sticker, not the backing
    perf_kp: int = Field(default=53, ge=1, le=60)  # perforation, through the backing
    offered: bool = True  # selectable for sheets even while no printer has it loaded


DEFAULT_PRESET = "standard"
# From docs/pixcut-usb-protocol.md: 42 is what the official app uses for the
# regular vinyl sheets, 35 a starting point for Oracal 651. 53 is the default
# of the reference implementation.
BUILTIN_PRESETS: Dict[str, CutPreset] = {
    DEFAULT_PRESET: CutPreset(name="Vinyl (standard)", kp=42),
    "oracal651": CutPreset(name="Thin vinyl (Oracal 651)", kp=35, offered=False),
}


class StudioSettings(BaseModel):
    # Staff's own presets, and built-in ones with changed pressures (same id)
    presets: Dict[str, CutPreset] = Field(default_factory=dict)
    kp_max: int = Field(default=60, ge=1, le=100)  # validator limit for any KP in a cut file
    perf_enabled: bool = False
    perf_dash_mm: float = Field(default=8.0, gt=0, le=50)
    perf_gap_mm: float = Field(default=0.05, gt=0, le=10)
    edge_margin_mm: float = Field(default=2.5, ge=1.0, le=20)  # cutlines stay this far inside the sheet
    bleed_mm: float = Field(default=1.0, ge=0, le=5)  # artwork printed beyond its cutline
    default_spacing_mm: float = Field(default=2.0, ge=0, le=20)
    default_sticker_width_mm: float = Field(default=50.0, gt=5, le=180)
    max_cut_length_mm: float = Field(default=60_000.0, gt=0)
    default_cut_shape: CutShape = "contour"  # cutline shape of newly added images

    # Which jobs wait for staff: "all", "remote" (jobs sent from the kiosk
    # print directly) or "none" (every job prints directly).
    approval: Literal["all", "remote", "none"] = "all"

    # What browsers see of each other, see access.Policy
    upload_visibility: UploadVisibility = "kiosk"
    draft_visibility: DraftVisibility = "private"
    queue_visibility: QueueVisibility = "private"
    kiosk_sees_all: bool = True

    # Where staff may log in (always with the PIN): "kiosk" (admin_hosts only),
    # "listed" (also the addresses/networks in staff_hosts) or "any" device.
    staff_access: Literal["kiosk", "listed", "any"] = "kiosk"
    staff_hosts: List[str] = Field(default_factory=list, max_length=100)
    staff_idle_minutes: int = Field(default=3, ge=1, le=60)  # the UI logs out after this long without input

    pin_hash: Optional[str] = None  # "salt$sha256"; None = PIN not set yet
    kiosk_title: str = "PixCut Studio"

    @model_validator(mode="before")
    @classmethod
    def _upgrade(cls, data: Any) -> Any:
        """Settings files from before 0.3.0 have ``require_approval``."""
        if isinstance(data, dict) and "require_approval" in data:
            data = dict(data)
            old = data.pop("require_approval")
            data.setdefault("approval", "all" if old else "remote")
        # Before presets there was one knife pressure for everything: keep it.
        if isinstance(data, dict) and ("kp" in data or "perf_kp" in data):
            data = dict(data)
            std = BUILTIN_PRESETS[DEFAULT_PRESET]
            old = CutPreset(name=std.name, kp=data.pop("kp", std.kp), perf_kp=data.pop("perf_kp", std.perf_kp))
            if old != std:
                data["presets"] = {DEFAULT_PRESET: old.model_dump(), **data.get("presets", {})}
        return data

    @field_validator("staff_hosts")
    @classmethod
    def _networks(cls, hosts: List[str]) -> List[str]:
        out = [h.strip() for h in hosts if h.strip()]
        for h in out:
            try:
                ipaddress.ip_network(h, strict=False)
            except ValueError:
                raise ValueError(f"not an IP address or network: {h}") from None
        return out

    def all_presets(self) -> Dict[str, CutPreset]:
        """Built-in presets (with staff's changes), then staff's own ones."""
        return {**BUILTIN_PRESETS, **self.presets}

    def presets_out(self) -> List[Dict[str, Any]]:
        out = []
        for id, p in self.all_presets().items():
            std = BUILTIN_PRESETS.get(id)
            out.append({"id": id, **p.model_dump(), "changed": std is not None and (p.kp, p.perf_kp) != (std.kp, std.perf_kp),
                        "default": {"kp": std.kp, "perf_kp": std.perf_kp} if std else None})
        return out

    def check_presets(self) -> None:
        for p in self.all_presets().values():
            if max(p.kp, p.perf_kp if self.perf_enabled else 0) > self.kp_max:
                raise ValueError(f"The material “{p.name}” has a higher knife pressure than {self.kp_max}. Change the material first.")

    def policy(self) -> Policy:
        return Policy(self.upload_visibility, self.draft_visibility, self.queue_visibility, self.kiosk_sees_all)

    def needs_approval(self, kiosk: bool) -> bool:
        return self.approval == "all" or (self.approval == "remote" and not kiosk)


def hash_pin(pin: str, salt: Optional[str] = None) -> str:
    salt = salt or secrets.token_hex(8)
    digest = hashlib.pbkdf2_hmac("sha256", pin.encode(), salt.encode(), 100_000).hex()
    return f"{salt}${digest}"


def check_pin(pin: str, stored: Optional[str]) -> bool:
    if not stored or "$" not in stored:
        return False
    salt, _ = stored.split("$", 1)
    return hmac.compare_digest(hash_pin(pin, salt), stored)


class SettingsStore:
    """Thread-safe, atomically persisted ``StudioSettings``."""

    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.RLock()
        if path.exists():
            self._settings = StudioSettings.model_validate_json(path.read_text())
        else:
            self._settings = StudioSettings()

    def get(self) -> StudioSettings:
        with self._lock:
            return self._settings.model_copy(deep=True)

    def update(self, **changes) -> StudioSettings:
        with self._lock:
            data = self._settings.model_dump()
            data.update(changes)
            new = StudioSettings.model_validate(data)
            if (new.kp_max, new.perf_enabled) != (self._settings.kp_max, self._settings.perf_enabled):
                new.check_presets()
            _atomic_write(self.path, new.model_dump_json(indent=2))
            self._settings = new
            return new.model_copy(deep=True)


    def save_preset(self, preset: CutPreset, preset_id: Optional[str] = None) -> None:
        """Add a preset, or change the one with this id. Built-in ones keep their name."""
        with self._lock:
            s = self._settings
            presets = s.all_presets()
            if preset_id is None:
                preset_id = uuid.uuid4().hex
            elif preset_id not in presets:
                raise KeyError(preset_id)
            name = BUILTIN_PRESETS[preset_id].name if preset_id in BUILTIN_PRESETS else preset.name.strip()
            if not name:
                raise ValueError("The material needs a name.")
            if any(p.name.casefold() == name.casefold() for id, p in presets.items() if id != preset_id):
                raise ValueError("There is already a material with this name.")
            if max(preset.kp, preset.perf_kp) > s.kp_max:
                raise ValueError(f"The knife pressure can be at most {s.kp_max}.")
            changed = {**s.presets, preset_id: preset.model_copy(update={"name": name})}
            if changed[preset_id] == BUILTIN_PRESETS.get(preset_id):
                del changed[preset_id]
            self.update(presets={k: p.model_dump() for k, p in changed.items()})

    def remove_preset(self, preset_id: str) -> None:
        """Delete a preset; a built-in one goes back to its default pressures."""
        with self._lock:
            s = self._settings
            if preset_id not in s.all_presets():
                raise KeyError(preset_id)
            std = BUILTIN_PRESETS.get(preset_id)
            if std:
                self.save_preset(std.model_copy(update={"offered": s.all_presets()[preset_id].offered}), preset_id)
            else:
                self.update(presets={k: p.model_dump() for k, p in s.presets.items() if k != preset_id})


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text)
    os.replace(tmp, path)


def dump_default_config() -> str:
    return json.dumps(json.loads(ServerConfig().model_dump_json()), indent=2)
