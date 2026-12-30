"""Physical media definitions and coordinate conventions.

All layout geometry is in millimetres on the *logical* sheet: origin at the
top-left of the printable raster, x to the right, y down. The logical sheet is
the nominal inch size the firmware rasterises at 300 DPI (4x7" -> 1200x2100 px).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Optional, Tuple

MM_PER_IN = 25.4
PRINT_DPI = 300
PLT_UNITS_PER_IN = 1016  # cutter grid, see docs/pixcut-usb-protocol.md
PLT_UNITS_PER_MM = PLT_UNITS_PER_IN / MM_PER_IN  # = 40.0


@dataclass(frozen=True)
class Media:
    key: str
    label: str
    width_mm: float
    height_mm: float
    media_size: int  # protocol media-size code
    media_type: int  # protocol media-type code
    can_cut: bool

    @property
    def raster_size(self) -> Tuple[int, int]:
        return (
            round(self.width_mm / MM_PER_IN * PRINT_DPI),
            round(self.height_mm / MM_PER_IN * PRINT_DPI),
        )

    def to_dict(self) -> dict:
        return {
            "key": self.key,
            "label": self.label,
            "width_mm": self.width_mm,
            "height_mm": self.height_mm,
            "can_cut": self.can_cut,
        }


MEDIA: Dict[str, Media] = {
    "sticker_4x7": Media("sticker_4x7", 'Sticker sheet 4x7" (print + cut)', 101.6, 177.8, 5013, 2030, True),
    "photo_4x6": Media("photo_4x6", 'Photo paper 4x6" (print only)', 101.6, 152.4, 5012, 2010, False),
}
DEFAULT_MEDIA = "sticker_4x7"


def media_for_code(code: object) -> Optional[Media]:
    """The media with this protocol media-size code. None for others: printers
    were seen reporting 5009 (3x3") whatever paper was loaded."""
    return next((m for m in MEDIA.values() if str(m.media_size) == str(code)), None)


def get_media(key: str) -> Media:
    try:
        return MEDIA[key]
    except KeyError:
        raise ValueError(f"unknown media {key!r}") from None
