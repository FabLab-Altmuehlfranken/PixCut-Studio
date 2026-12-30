"""Who may see and change what.

Every browser gets a random, secret *owner key* (an HttpOnly cookie). That
key, not the display name, owns the browser's private images, drafts, jobs and
folders; the display name is only a label and may change at any time.

What browsers see of each other is a ``Policy``, set by staff. By default the
kiosk itself (an *admin host*, normally localhost) is trusted: it sees
everything and its uploads are shared. Other devices see shared images plus
their own, only their own drafts, and never another browser's display name.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Literal, Optional

UploadVisibility = Literal["kiosk", "shared", "private"]
DraftVisibility = Literal["private", "shared"]
QueueVisibility = Literal["private", "shared"]


@dataclass(frozen=True)
class Policy:
    """What browsers see of each other (staff settings of the same names)."""

    # New uploads: "kiosk" = shared when made at the kiosk, else private;
    # "shared" = always shared; "private" = always private.
    upload_visibility: UploadVisibility = "kiosk"
    draft_visibility: DraftVisibility = "private"  # "shared": everyone opens and edits all drafts
    queue_visibility: QueueVisibility = "private"  # "shared": everyone sees job names, owners and previews
    kiosk_sees_all: bool = True  # False: private things show at the kiosk only while staff are logged in


@dataclass(frozen=True)
class Viewer:
    key: str  # this browser's owner key
    kiosk: bool  # request comes from an admin host
    name: str = ""  # display label
    staff: bool = False  # logged in as staff
    policy: Policy = field(default_factory=Policy)

    @property
    def sees_all(self) -> bool:
        return self.staff or (self.kiosk and self.policy.kiosk_sees_all)

    # ---------------------------------------------------------------- assets
    @property
    def uploads_public(self) -> bool:
        """Whether images this viewer adds are shared with everyone."""
        mode = self.policy.upload_visibility
        return mode == "shared" or (mode == "kiosk" and self.kiosk)

    @property
    def folder_key(self) -> str:
        """Owner of the folders this viewer creates ("" = shared)."""
        return "" if self.uploads_public else self.key

    def can_view_asset(self, a: Dict[str, Any]) -> bool:
        return self.sees_all or bool(a.get("public")) or self.owns(a)

    def can_edit_asset(self, a: Dict[str, Any]) -> bool:
        if a.get("public"):
            # shared images: only the kiosk changes them (others duplicate),
            # except one's own when every upload is shared anyway
            return self.kiosk or (self.policy.upload_visibility == "shared" and self.owns(a))
        return self.owns(a) or (self.kiosk and self.sees_all)

    # ---------------------------------------------------------------- drafts / jobs / folders
    @property
    def sees_all_drafts(self) -> bool:
        return self.sees_all or self.policy.draft_visibility == "shared"

    def can_access_draft(self, d: Dict[str, Any]) -> bool:
        return self.sees_all_drafts or self.owns(d)

    def draft_owner_label(self, d: Dict[str, Any]) -> str:
        return d.get("owner", "") if self.can_access_draft(d) else ""

    def sees_job(self, j: Dict[str, Any]) -> bool:
        """Name, owner and preview of a job (not its note or messages)."""
        return self.policy.queue_visibility == "shared" or self.sees_owner_of(j)

    def owns(self, row: Dict[str, Any]) -> bool:
        return bool(self.key) and row.get("owner_key") == self.key

    def sees_owner_of(self, row: Dict[str, Any]) -> bool:
        """Whether this viewer may learn everything about ``row``."""
        return self.sees_all or self.owns(row)

    def owner_label(self, row: Dict[str, Any]) -> str:
        return row.get("owner", "") if self.sees_owner_of(row) else ""


KIOSK = Viewer(key="", kiosk=True)  # internal callers, tests


def or_kiosk(viewer: Optional[Viewer]) -> Viewer:
    return viewer if viewer is not None else KIOSK
