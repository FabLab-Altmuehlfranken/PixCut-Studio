import type { Msg } from "./i18n.svelte";
import type { BackgroundSettings, CutSettings } from "./types";

// Mirrors the Python dataclass defaults (geometry/imaging.py, geometry/cutline.py).
export const BG_DEFAULTS: BackgroundSettings = {
  mode: "auto",
  tolerance: 12,
  softness: 4,
  contiguous: true,
  from_border: true,
  seeds: [],
  keep_seeds: [],
  shrink_px: 0,
  alpha_threshold: 128,
};

export const CUT_DEFAULTS: CutSettings = {
  shape: "contour",
  offset_mm: 1,
  rounding_mm: 4,
  smooth_mm: 4,
  merge: true,
  merge_mm: 6,
  fill_holes: true,
  corner_radius_mm: 3,
  min_island_mm2: 0.5,
  border_color: null,
  scale_with_size: true,
  text_blocks: true,
};

export const CUT_PRESETS: { key: string; label: Msg; hint: Msg; values: Partial<CutSettings> }[] = [
  { key: "tight", label: "Tight", hint: "Follows the artwork closely", values: { offset_mm: 0.75, rounding_mm: 1, smooth_mm: 0 } },
  { key: "smooth", label: "Smooth", hint: "Classic die-cut sticker look", values: { offset_mm: 1, rounding_mm: 4, smooth_mm: 4 } },
  { key: "bubble", label: "Very smooth", hint: "Soft bubble outline", values: { offset_mm: 2, rounding_mm: 8, smooth_mm: 8 } },
];

export const SHAPES: { key: CutSettings["shape"]; label: Msg }[] = [
  { key: "contour", label: "Follow artwork" },
  { key: "convex", label: "Convex hull" },
  { key: "rounded_rect", label: "Rounded rectangle" },
  { key: "circle", label: "Circle" },
  { key: "frame", label: "Image frame (photo)" },
  { key: "none", label: "Don't cut (print only)" },
];
