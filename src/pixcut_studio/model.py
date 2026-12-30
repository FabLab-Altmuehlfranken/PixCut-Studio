"""Document model shared by the geometry engine, storage and the HTTP API."""
from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field, field_validator

from .config import DEFAULT_PRESET
from .geometry.media import DEFAULT_MEDIA, MEDIA


class Placement(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    asset_id: str = Field(min_length=1, max_length=64)
    x: float  # centre, mm from the sheet's left edge
    y: float  # centre, mm from the sheet's top edge
    width: float = Field(gt=0.5, le=1000)  # printed width of the image in mm
    rotation: float = 0.0  # degrees, clockwise
    flip: bool = False
    locked: bool = False  # auto-arrange leaves locked stickers where they are

    @field_validator("rotation")
    @classmethod
    def _norm_rotation(cls, v: float) -> float:
        v = v % 360.0
        return 0.0 if abs(v - 360.0) < 1e-9 else v


class Sheet(BaseModel):
    media: str = DEFAULT_MEDIA
    material: str = Field(default=DEFAULT_PRESET, max_length=64)  # id of a config.CutPreset; only for media that can be cut
    placements: List[Placement] = Field(default_factory=list, max_length=500)
    spacing_mm: float = Field(default=2.0, ge=0, le=20)  # wanted gap between cutlines
    background: Optional[str] = None  # sheet background colour (print only), e.g. "#ffffff"
    # Uniform sticker size for this sheet: stickers are sized to fit within
    # these limits (either, both or none may be set).
    sticker_max_width_mm: Optional[float] = Field(default=None, gt=0, le=1000)
    sticker_max_height_mm: Optional[float] = Field(default=None, gt=0, le=1000)

    @field_validator("media")
    @classmethod
    def _known_media(cls, v: str) -> str:
        if v not in MEDIA:
            raise ValueError(f"unknown media {v!r}")
        return v

    @field_validator("background")
    @classmethod
    def _colour(cls, v: Optional[str]) -> Optional[str]:
        return _check_colour(v)


def _check_colour(v: Optional[str]) -> Optional[str]:
    if v is None or v == "":
        return None
    s = v.strip()
    if not (s.startswith("#") and len(s) in (4, 7) and all(c in "0123456789abcdefABCDEF" for c in s[1:])):
        raise ValueError("colour must be #rgb or #rrggbb")
    return s.lower()


class AssetSettings(BaseModel):
    """Per-image processing settings."""

    background: Dict[str, Any] = Field(default_factory=dict)  # geometry.imaging.BackgroundSettings
    cut: Dict[str, Any] = Field(default_factory=dict)  # geometry.cutline.CutSettings
    # auto  : use the cutline embedded in the SVG / attached cut file, else trace
    # trace : always trace from the artwork
    # file  : only the embedded/attached cutline
    cut_source: Literal["auto", "trace", "file"] = "auto"
    default_width_mm: Optional[float] = Field(default=None, gt=1, le=1000)


class Issue(BaseModel):
    level: Literal["error", "warning"]
    code: str
    message: str
    placements: List[str] = Field(default_factory=list)
