"""Who may see and change what.

Every browser gets a random, secret *owner key* (an HttpOnly cookie). That
key, not the display name, owns the browser's private images, drafts, jobs and
folders; the display name is only a label and may change at any time.

The kiosk itself (an *admin host*, by default localhost) is trusted: it sees
everything, its uploads are public, and it alone sees all drafts. Other
devices see public images plus their own, only their own drafts, and never
another browser's display name.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Optional


@dataclass(frozen=True)
class Viewer:
    key: str  # this browser's owner key
    kiosk: bool  # request comes from an admin host
    name: str = ""  # display label

    # ---------------------------------------------------------------- assets
    def can_view_asset(self, a: Dict[str, Any]) -> bool:
        return self.kiosk or bool(a.get("public")) or self.owns(a)

    def can_edit_asset(self, a: Dict[str, Any]) -> bool:
        # public images are shared: only the kiosk changes them (others duplicate)
        return self.kiosk or (not a.get("public") and self.owns(a))

    # ---------------------------------------------------------------- drafts / jobs / folders
    def can_access_draft(self, d: Dict[str, Any]) -> bool:
        return self.kiosk or self.owns(d)

    def owns(self, row: Dict[str, Any]) -> bool:
        return bool(self.key) and row.get("owner_key") == self.key

    def sees_owner_of(self, row: Dict[str, Any]) -> bool:
        """Whether this viewer may learn the display name on ``row``."""
        return self.kiosk or self.owns(row)

    def owner_label(self, row: Dict[str, Any]) -> str:
        return row.get("owner", "") if self.sees_owner_of(row) else ""


KIOSK = Viewer(key="", kiosk=True)  # internal callers, tests


def or_kiosk(viewer: Optional[Viewer]) -> Viewer:
    return viewer if viewer is not None else KIOSK
