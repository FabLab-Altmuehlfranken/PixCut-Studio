"""Server configuration.

Two layers:
* ``ServerConfig``, deployment settings from a JSON file or CLI flags (bind
  address, data directory, which hosts may approve and print, printer backend).
* ``StudioSettings``, operational settings that staff change from the admin
  page (knife pressure, perf-cut, margins, PIN). Persisted in the data dir.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import threading
from pathlib import Path
from typing import List, Literal, Optional

from pydantic import BaseModel, Field


class ServerConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8000
    data_dir: Path = Path("data")
    # Clients allowed to log in as staff (approve, print, settings). Loopback
    # only by default: approval happens at the kiosk itself.
    admin_hosts: List[str] = Field(default_factory=lambda: ["127.0.0.1", "::1"])
    printer_backend: Literal["usb", "simulator"] = "usb"
    simulator_print_s: float = Field(default=6.0, ge=0, le=3600)  # how long a simulated print takes
    usb_vid: Optional[int] = None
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
    source_url: str = "https://git.lewd.wtf/ciapa/pixcut-linux"

    @classmethod
    def load(cls, path: Optional[Path]) -> "ServerConfig":
        if path and path.exists():
            return cls.model_validate_json(path.read_text())
        return cls()


class StudioSettings(BaseModel):
    kp: int = Field(default=42, ge=1, le=60)  # kiss-cut knife pressure
    kp_max: int = Field(default=60, ge=1, le=100)  # validator limit for any KP in a cut file
    perf_enabled: bool = False
    perf_kp: int = Field(default=53, ge=1, le=60)
    perf_dash_mm: float = Field(default=8.0, gt=0, le=50)
    perf_gap_mm: float = Field(default=0.05, gt=0, le=10)
    edge_margin_mm: float = Field(default=2.5, ge=1.0, le=20)  # cutlines stay this far inside the sheet
    bleed_mm: float = Field(default=1.0, ge=0, le=5)  # artwork printed beyond its cutline
    default_spacing_mm: float = Field(default=2.0, ge=0, le=20)
    default_sticker_width_mm: float = Field(default=50.0, gt=5, le=180)
    max_cut_length_mm: float = Field(default=60_000.0, gt=0)
    require_approval: bool = True  # False: jobs from admin hosts go straight to the queue
    pin_hash: Optional[str] = None  # "salt$sha256"; None = PIN not set yet
    kiosk_title: str = "PixCut Studio"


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
        self._lock = threading.Lock()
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
            _atomic_write(self.path, new.model_dump_json(indent=2))
            self._settings = new
            return new.model_copy(deep=True)


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text)
    os.replace(tmp, path)


def dump_default_config() -> str:
    return json.dumps(json.loads(ServerConfig().model_dump_json()), indent=2)
