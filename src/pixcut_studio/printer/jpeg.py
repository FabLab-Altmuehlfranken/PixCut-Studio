"""Print-raster helpers (ported verbatim from the reference ``image_to_cut``).

Compatibility critical: registration padding and the JPEG byte budget are
what the firmware accepts. Do not change without hardware verification.
"""
from __future__ import annotations

import io
from typing import Optional, Tuple

PRINTER_MARGIN_X_PX: int = 8
PRINTER_MARGIN_Y_PX: int = 14

def add_printer_margins(image):
    """
    Place a confirmed logical 300-DPI sheet raster inside the firmware raster.

    4x7: 1200x2100 -> 1216x2128
    4x6: 1200x1800 -> 1216x1828

    Already-padded images are returned as RGB without adding margins again.
    Unknown/custom dimensions are left unchanged rather than guessing.
    """
    from PIL import Image

    rgb = image.convert("RGB")
    logical_to_padded = {
        (1200, 2100): (1216, 2128),
        (1200, 1800): (1216, 1828),
    }
    if rgb.size in logical_to_padded.values():
        return rgb

    padded_size = logical_to_padded.get(rgb.size)
    if padded_size is None:
        return rgb

    padded = Image.new("RGB", padded_size, (255, 255, 255))
    padded.paste(rgb, (PRINTER_MARGIN_X_PX, PRINTER_MARGIN_Y_PX))
    return padded


# Print JPEG size budget.  Field reports (DHP700, fw 1.0.34_0073) saw a
# ~757 KB JPEG fail with transfer-status 3 while sheets around 470 KB always
# transferred cleanly, so generated sheets aim for <= ~500 KB.  The hard limit
# is the ~1 MiB device ceiling enforced by the orchestrator.
PRINT_JPEG_TARGET_BYTES: int = 500_000
PRINT_JPEG_MAX_BYTES: int = 1024 * 1024
PRINT_JPEG_MIN_TARGET_QUALITY: int = 70
_PRINT_JPEG_QUALITY_STEPS: Tuple[int, ...] = (95, 92, 90, 85, 80, 75, 70, 65, 60, 55, 50, 45)


def encode_print_jpeg(
    image,
    quality: int = 92,
    *,
    target_bytes: int = PRINT_JPEG_TARGET_BYTES,
    min_target_quality: int = PRINT_JPEG_MIN_TARGET_QUALITY,
    max_bytes: int = PRINT_JPEG_MAX_BYTES,
) -> Tuple[bytes, int]:
    """
    Encode a print raster as JPEG, stepping quality down to fit the transfer budget.

    Quality steps down from ``quality`` until the result is <= ``target_bytes``,
    but never below ``min_target_quality`` just to meet that soft target.  Only
    if the floor-quality result still exceeds ``max_bytes`` does it keep
    stepping down to fit the hard limit.  Returns ``(jpeg_bytes, quality)``;
    if nothing fits ``max_bytes`` the smallest attempt is returned and the
    caller's hard-limit check rejects it.
    """
    rgb = image.convert("RGB")
    steps = [quality] + [q for q in _PRINT_JPEG_QUALITY_STEPS if q < quality]

    floor_result: Optional[Tuple[bytes, int]] = None
    last: Optional[Tuple[bytes, int]] = None
    for q in steps:
        if q < min_target_quality and floor_result is not None and len(floor_result[0]) <= max_bytes:
            # Soft target missed at the floor quality, but the hard limit is met.
            return floor_result
        buf = io.BytesIO()
        rgb.save(buf, format="JPEG", quality=q)
        last = (buf.getvalue(), q)
        if q >= min_target_quality:
            if len(last[0]) <= target_bytes:
                return last
            floor_result = last
        elif len(last[0]) <= max_bytes:
            return last
    if floor_result is not None and len(floor_result[0]) <= max_bytes:
        return floor_result
    assert last is not None
    return last


