"""Staff (admin) authentication: allowed client host AND PIN.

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
from typing import Dict, Iterable, Optional

from fastapi import HTTPException, Request

COOKIE = "pixcut_staff"
# A staff session ends this long after the last staff action. The UI logs out
# much sooner (on leaving the Staff tab, or after 3 idle minutes); this is the
# backstop. Status polls (/api/info) don't extend it.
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
    def __init__(self, allowed_hosts: Iterable[str]):
        self.allowed = list(allowed_hosts)
        self._tokens: Dict[str, float] = {}
        self._fails: Dict[str, list] = {}
        self._lock = threading.Lock()

    def is_staff_host(self, request: Request) -> bool:
        return host_allowed(client_ip(request), self.allowed)

    def create(self) -> str:
        token = secrets.token_urlsafe(32)
        with self._lock:
            self._tokens[token] = _now() + SESSION_TTL_S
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
        with self._lock:
            exp = self._tokens.get(token)
            if exp is None or exp < _now():
                self._tokens.pop(token, None)
                return False
            if touch:
                self._tokens[token] = _now() + SESSION_TTL_S
            return True

    def require(self, request: Request) -> None:
        if not self.is_staff_host(request):
            raise HTTPException(403, "Staff actions are only allowed from the kiosk itself")
        if not self.valid(request, touch=True):
            raise HTTPException(401, "Staff login required")

    def check_lockout(self, ip: str) -> None:
        with self._lock:
            fails = [t for t in self._fails.get(ip, []) if t > _now() - LOCKOUT_S]
            self._fails[ip] = fails
            if len(fails) >= MAX_FAILS:
                raise HTTPException(429, "Too many wrong PINs; try again in a few minutes")

    def record_fail(self, ip: str) -> None:
        with self._lock:
            self._fails.setdefault(ip, []).append(_now())

    def clear_fails(self, ip: str) -> None:
        with self._lock:
            self._fails.pop(ip, None)
