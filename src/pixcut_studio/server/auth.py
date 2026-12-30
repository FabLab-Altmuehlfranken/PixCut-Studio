"""Staff (admin) authentication: allowed client host AND PIN.

The kiosk (``admin_hosts``) may always log in; staff can allow more devices in
the settings (``staff_access``), which takes effect at once, also for sessions
that are already open.

The client address is taken from the TCP connection only. Proxy headers such
as X-Forwarded-For are deliberately ignored; uvicorn runs with
``proxy_headers=False``. Sessions are random tokens held in memory, so a
restart logs everyone out. Cookies are SameSite=Strict and HttpOnly.
"""
from __future__ import annotations

import ipaddress
import secrets
import threading
import time
from typing import Callable, Dict, Iterable, Optional

from fastapi import HTTPException, Request

from ..config import StudioSettings

COOKIE = "pixcut_staff"
# A staff session ends this long after the last staff action (or a little after
# staff_idle_minutes, if that is longer). The UI logs out much sooner (on
# leaving the Staff tab, or after staff_idle_minutes); this is the backstop. Status polls (/api/info) don't extend it.
SESSION_TTL_S = 15 * 60
_now = time.time  # replaced in tests
LOGIN_DELAY_S = 1.0  # slows down PIN guessing
MAX_FAILS = 10  # per client, then a lockout
LOCKOUT_S = 300


def client_ip(request: Request) -> str:
    host = request.client.host if request.client else ""
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return host
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        return str(ip.ipv4_mapped)
    return str(ip)


def host_allowed(ip: str, allowed: Iterable[str]) -> bool:
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return ip in allowed
    for entry in allowed:
        try:
            if addr in ipaddress.ip_network(entry, strict=False):
                return True
        except ValueError:
            if entry == ip:
                return True
    return False


class StaffSessions:
    def __init__(self, kiosk_hosts: Iterable[str], settings: Callable[[], StudioSettings] = StudioSettings):
        self.kiosk_hosts = list(kiosk_hosts)
        self._settings = settings
        self._tokens: Dict[str, float] = {}
        self._fails: Dict[str, list] = {}
        self._lock = threading.Lock()

    def is_kiosk(self, request: Request) -> bool:
        return host_allowed(client_ip(request), self.kiosk_hosts)

    def is_staff_host(self, request: Request) -> bool:
        """Whether staff may log in from this device."""
        if self.is_kiosk(request):
            return True
        s = self._settings()
        return s.staff_access == "any" or (
            s.staff_access == "listed" and host_allowed(client_ip(request), s.staff_hosts))

    def _ttl(self) -> float:
        return max(SESSION_TTL_S, (self._settings().staff_idle_minutes + 5) * 60)

    def lockout_key(self, request: Request) -> str:
        """Wrong PINs are counted per kiosk address, but together for all other
        devices: on a LAN a guesser can take a new address at will. The kiosk
        itself stays usable when the others are locked out."""
        return client_ip(request) if self.is_kiosk(request) else "remote"

    def create(self) -> str:
        token = secrets.token_urlsafe(32)
        ttl = self._ttl()
        with self._lock:
            self._tokens[token] = _now() + ttl
        return token

    def drop(self, token: Optional[str]) -> None:
        if token:
            with self._lock:
                self._tokens.pop(token, None)

    def valid(self, request: Request, touch: bool = False) -> bool:
        if not self.is_staff_host(request):
            return False
        token = request.cookies.get(COOKIE)
        if not token:
            return False
        ttl = self._ttl() if touch else 0.0
        with self._lock:
            exp = self._tokens.get(token)
            if exp is None or exp < _now():
                self._tokens.pop(token, None)
                return False
            if touch:
                self._tokens[token] = _now() + ttl
            return True

    def require(self, request: Request) -> None:
        if not self.is_staff_host(request):
            raise HTTPException(403, "Staff actions are not allowed from this device")
        if not self.valid(request, touch=True):
            raise HTTPException(401, "Staff login required")

    def begin_attempt(self, key: str) -> None:
        """Count a PIN attempt as failed until ``clear_fails``. Counting before
        the PIN is checked keeps parallel attempts from slipping past the limit."""
        with self._lock:
            fails = [t for t in self._fails.get(key, []) if t > _now() - LOCKOUT_S]
            self._fails[key] = fails
            if len(fails) >= MAX_FAILS:
                raise HTTPException(429, "Too many wrong PINs; try again in a few minutes")
            fails.append(_now())

    def clear_fails(self, key: str) -> None:
        with self._lock:
            self._fails.pop(key, None)
