export interface Media {
  key: string;
  label: string;
  width_mm: number;
  height_mm: number;
  can_cut: boolean;
}

export interface Material {
  id: string;
  name: string;
  loaded: boolean; // in a printer that takes jobs
}

export interface Info {
  version: string;
  license: string;
  source_url: string;
  title: string;
  media: Media[];
  materials: Material[]; // to choose from for a sheet
  edge_margin_mm: number;
  default_spacing_mm: number;
  default_sticker_width_mm: number;
  require_approval: boolean; // for jobs sent from this device
  uploads_public: boolean; // images added here are shared with everyone
  sees_all_drafts: boolean;
  names_shared: boolean; // other visitors see display names (on jobs or drafts)
  staff_idle_minutes: number;
  printer_backend: string;
  staff_host: boolean; // staff may log in from this device
  kiosk: boolean; // this browser runs on the kiosk itself
  cpu: { workers: number; busy: number; waiting: number };
  staff: boolean;
  pin_set: boolean;
  changes: number;
}

export interface BackgroundSettings {
  mode: "auto" | "none" | "alpha" | "wand";
  tolerance: number;
  softness: number;
  contiguous: boolean;
  from_border: boolean;
  seeds: [number, number][];
  keep_seeds: [number, number][];
  shrink_px: number;
  alpha_threshold: number;
}

export type CutShape = "contour" | "convex" | "rounded_rect" | "circle" | "frame" | "none";

export interface CutSettings {
  shape: CutShape;
  offset_mm: number;
  rounding_mm: number;
  smooth_mm: number;
  merge: boolean;
  merge_mm: number;
  fill_holes: boolean;
  corner_radius_mm: number;
  min_island_mm2: number;
  border_color: string | null;
  scale_with_size: boolean;
  text_blocks: boolean;
}

export interface AssetSettings {
  background: Partial<BackgroundSettings>;
  cut: Partial<CutSettings>;
  cut_source: "auto" | "trace" | "file";
  default_width_mm: number | null;
}

export interface Asset {
  id: string;
  name: string;
  folder: string;
  kind: "raster" | "svg";
  ext: string;
  size_bytes: number;
  width_px: number;
  height_px: number;
  aspect: number;
  natural_width_mm: number | null;
  default_width_mm: number;
  has_cutfile: boolean;
  file_cut: boolean;
  settings: AssetSettings;
  revision: number;
  owner: string; // empty unless it is yours (or you are at the kiosk)
  public: boolean; // visible to everyone (uploaded at the kiosk)
  mine: boolean;
  editable: boolean;
  created_at: number;
  updated_at: number;
  background_mode?: string;
  cut_source?: string;
}

export interface Folder {
  path: string;
  count: number;
}

export interface Placement {
  id: string;
  asset_id: string;
  x: number;
  y: number;
  width: number;
  rotation: number;
  flip: boolean;
  locked: boolean;
}

export interface Sheet {
  media: string;
  material: string; // Material id, for media that can be cut
  placements: Placement[];
  spacing_mm: number;
  background: string | null;
  sticker_max_width_mm?: number | null;
  sticker_max_height_mm?: number | null;
}

export interface Draft {
  id: string;
  name: string;
  owner: string;
  mine: boolean;
  sheet: Sheet;
  version: number;
  created_at: number;
  updated_at: number;
}

export interface DraftSummary {
  id: string;
  name: string;
  owner: string;
  mine: boolean;
  version: number;
  media: string;
  count: number;
  created_at: number;
  updated_at: number;
}

export interface Issue {
  level: "error" | "warning";
  code: string;
  message: string;
  placements: string[];
}

export interface CutReport {
  ok: boolean;
  errors: string[];
  warnings: string[];
  paths: number;
  points: number;
  cut_length_mm: number;
  kp_values: number[];
}

export interface Job {
  id: string;
  draft_id: string | null;
  name: string; // name, owner and note are empty on other people's jobs
  owner: string;
  note: string;
  mine: boolean;
  details: boolean;
  status: "pending" | "queued" | "printing" | "done" | "failed" | "rejected" | "cancelled";
  message: string;
  progress: number | null;
  position: number | null;
  printer: string; // name of the printer that has or had it
  media: string;
  count: number;
  issues: Issue[];
  cut: CutReport | null; // kp_values is empty until a printer has the job
  material: string; // name; empty for sheets that are not cut
  jpeg_bytes: number;
  created_at: number;
  approved_at: number | null;
  started_at: number | null;
  finished_at: number | null;
}

export interface CutPath {
  width_mm: number;
  path: string;
  bounds: [number, number, number, number] | null;
  source: string;
}

export interface Printer {
  id: string;
  name: string;
  paper: string | null; // media key; null = unknown, gets every job
  enabled: boolean; // takes jobs
  preset: string; // id of the loaded material
  connected: boolean;
  state: string;
  label: string;
  detail?: string;
  sub_state?: string | null;
  alerts?: string;
  simulated?: boolean;
  // staff only
  material?: string; // "auto", "any" or a media key
  priority?: number;
  detected?: string | null;
  serial?: string;
  port?: string;
}

export interface PrinterPatch {
  name?: string;
  material?: string;
  priority?: number;
  preset?: string;
  enabled?: boolean;
}

export interface CutPreset {
  id: string;
  name: string;
  kp: number;
  perf_kp: number;
  offered: boolean; // selectable for sheets even while not loaded
  changed: boolean; // a built-in one with other pressures than its defaults
  default: { kp: number; perf_kp: number } | null; // null: made by staff
}

export type PresetInput = Pick<CutPreset, "name" | "kp" | "perf_kp" | "offered">;

export interface CutPresets {
  presets: CutPreset[];
  kp_max: number;
}

export interface StudioSettings {
  kp_max: number;
  perf_enabled: boolean;
  perf_dash_mm: number;
  perf_gap_mm: number;
  edge_margin_mm: number;
  bleed_mm: number;
  default_spacing_mm: number;
  default_sticker_width_mm: number;
  max_cut_length_mm: number;
  default_cut_shape: CutShape;
  approval: "all" | "remote" | "none";
  upload_visibility: "kiosk" | "shared" | "private";
  draft_visibility: "private" | "shared";
  queue_visibility: "private" | "shared";
  kiosk_sees_all: boolean;
  staff_access: "kiosk" | "listed" | "any";
  staff_hosts: string[];
  staff_idle_minutes: number;
  kiosk_title: string;
}
