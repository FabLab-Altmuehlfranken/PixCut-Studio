import type {
  Asset,
  AssetSettings,
  CutPath,
  Draft,
  DraftSummary,
  Folder,
  Info,
  Issue,
  Job,
  CutPresets,
  Printer,
  PrinterPatch,
  Sheet,
  StudioSettings,
} from "./types";

export class ApiError extends Error {
  status: number;
  body: any;
  constructor(status: number, message: string, body: any) {
    super(message);
    this.status = status;
    this.body = body;
  }
}

function detailMessage(body: any, fallback: string): string {
  const d = body?.detail;
  if (typeof d === "string") return d;
  if (d?.message) return d.message;
  if (Array.isArray(d)) return d.map((e: any) => `${(e.loc || []).slice(1).join(".")}: ${e.msg}`).join("; ");
  return fallback;
}

async function req<T>(method: string, url: string, body?: unknown, opts: { form?: FormData } = {}): Promise<T> {
  const init: RequestInit = { method, credentials: "same-origin" };
  if (opts.form) {
    init.body = opts.form;
  } else if (body !== undefined) {
    init.body = JSON.stringify(body);
    init.headers = { "Content-Type": "application/json" };
  }
  const res = await fetch(url, init);
  const type = res.headers.get("content-type") || "";
  const data = type.includes("application/json") ? await res.json() : await res.blob();
  if (!res.ok) throw new ApiError(res.status, detailMessage(data, res.statusText), data);
  return data as T;
}

const q = (params: Record<string, string | number | boolean | undefined | null>) => {
  const s = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== "") s.set(k, String(v));
  const str = s.toString();
  return str ? `?${str}` : "";
};

export const api = {
  info: () => req<Info>("GET", "/api/info"),
  changes: (since: number, signal?: AbortSignal) =>
    fetch(`/api/changes${q({ since, timeout: 25 })}`, { signal }).then((r) => r.json() as Promise<{ changes: number }>),

  folders: () => req<Folder[]>("GET", "/api/folders"),
  createFolder: (path: string) => req("POST", "/api/folders", { path }),
  renameFolder: (old: string, path: string) => req("PATCH", "/api/folders", { old, new: path }),
  deleteFolder: (path: string) => req("DELETE", `/api/folders${q({ path })}`),

  assets: (folder?: string | null, recursive = false, search = "") =>
    req<Asset[]>("GET", `/api/assets${q({ folder: folder ?? undefined, recursive, q: search })}`),
  asset: (id: string) => req<Asset>("GET", `/api/assets/${id}`),
  upload: (files: File[], folder: string, owner: string) => {
    const form = new FormData();
    for (const f of files) form.append("files", f, f.name);
    form.append("folder", folder);
    form.append("owner", owner);
    return req<{ file: string; ok: boolean; error?: string; created?: boolean; asset?: Asset }[]>(
      "POST",
      "/api/assets",
      undefined,
      { form },
    );
  },
  patchAsset: (id: string, patch: { name?: string; folder?: string; settings?: AssetSettings; public?: boolean }) =>
    req<Asset>("PATCH", `/api/assets/${id}`, patch),
  deleteAsset: (id: string, force = false) => req("DELETE", `/api/assets/${id}${q({ force })}`),
  // copy_label: the word added to the copy's name, in the user's language
  duplicateAsset: (id: string, owner: string, copy_label: string) =>
    req<Asset>("POST", `/api/assets/${id}/duplicate${q({ owner, copy_label })}`),
  assetUsage: (id: string) => req<{ id: string; name: string; owner: string }[]>("GET", `/api/assets/${id}/usage`),
  cutline: (id: string, width: number) => req<CutPath>("GET", `/api/assets/${id}/cutline${q({ width: width.toFixed(1) })}`),
  previewCutline: (id: string, settings: AssetSettings, width_mm: number) =>
    req<CutPath>("POST", `/api/assets/${id}/preview/cutline`, { settings, width_mm }),
  previewBackground: (id: string, settings: AssetSettings) =>
    req<Blob>("POST", `/api/assets/${id}/preview/background`, { settings }),
  attachCutfile: (id: string, file: File) => {
    const form = new FormData();
    form.append("file", file, file.name);
    return req<Asset>("POST", `/api/assets/${id}/cutfile`, undefined, { form });
  },
  removeCutfile: (id: string) => req<Asset>("DELETE", `/api/assets/${id}/cutfile`),

  drafts: () => req<DraftSummary[]>("GET", "/api/drafts"),
  draft: (id: string) => req<Draft>("GET", `/api/drafts/${id}`),
  createDraft: (name: string, owner: string, sheet: Sheet) => req<Draft>("POST", "/api/drafts", { name, owner, sheet }),
  updateDraft: (id: string, version: number, patch: { name?: string; sheet?: Sheet; owner?: string }) =>
    req<Draft>("PUT", `/api/drafts/${id}`, { version, ...patch }),
  deleteDraft: (id: string) => req("DELETE", `/api/drafts/${id}`),
  duplicateDraft: (id: string, owner: string, copy_label: string) =>
    req<Draft>("POST", `/api/drafts/${id}/duplicate${q({ owner, copy_label })}`),
  /** Images from the file go to a subfolder of ``folder_label``. */
  importDraft: (file: File, owner: string, folder_label: string) => {
    const form = new FormData();
    form.append("file", file, file.name);
    form.append("owner", owner);
    form.append("folder_label", folder_label);
    return req<Draft>("POST", "/api/drafts/import", undefined, { form });
  },

  check: (sheet: Sheet, signal?: AbortSignal) =>
    fetch("/api/sheet/check", {
      method: "POST",
      body: JSON.stringify({ sheet }),
      headers: { "Content-Type": "application/json" },
      signal,
    }).then((r) => (r.ok ? (r.json() as Promise<{ issues: Issue[] }>) : { issues: [] })),
  arrange: (body: { sheet: Sheet; mode: "arrange" | "fill"; selection: string[]; rotations: string; time_budget_s?: number }) =>
    req<{ sheet: Sheet; placed: number; unplaced: string[]; added: number }>("POST", "/api/sheet/arrange", body),
  render: (sheet: Sheet, cutlines = true) => req<Blob>("POST", `/api/sheet/render${q({ cutlines, dpi: 150 })}`, { sheet }),

  jobs: () => req<Job[]>("GET", "/api/jobs"),
  submitJob: (body: { sheet: Sheet; name: string; owner: string; note: string; draft_id: string | null }) =>
    req<Job>("POST", "/api/jobs", body),
  cancelJob: (id: string) => req<Job>("POST", `/api/jobs/${id}/cancel`),
  approveJob: (id: string) => req<Job>("POST", `/api/jobs/${id}/approve`),
  rejectJob: (id: string, reason: string) => req<Job>("POST", `/api/jobs/${id}/reject`, { reason }),
  retryJob: (id: string) => req<Job>("POST", `/api/jobs/${id}/retry`),
  deleteJob: (id: string) => req("DELETE", `/api/jobs/${id}`),
  printers: () => req<{ printers: Printer[]; error: string }>("GET", "/api/printers"),
  updatePrinter: (id: string, patch: PrinterPatch) => req("PATCH", `/api/printers/${id}`, patch),
  presets: () => req<CutPresets>("GET", "/api/admin/presets"),
  addPreset: (p: { name: string; kp: number; perf_kp: number }) => req<CutPresets>("POST", "/api/admin/presets", p),
  changePreset: (id: string, p: { name: string; kp: number; perf_kp: number }) => req<CutPresets>("PUT", `/api/admin/presets/${id}`, p),
  removePreset: (id: string) => req<CutPresets>("DELETE", `/api/admin/presets/${id}`),
  forgetPrinter: (id: string) => req("DELETE", `/api/printers/${id}`),

  setupPin: (pin: string) => req("POST", "/api/admin/setup", { pin }),
  login: (pin: string) => req("POST", "/api/admin/login", { pin }),
  logout: () => req("POST", "/api/admin/logout"),
  changePin: (old: string, pin: string) => req("POST", "/api/admin/pin", { old, new: pin }),
  settings: () => req<StudioSettings>("GET", "/api/admin/settings"),
  saveSettings: (s: Partial<StudioSettings>) => req<StudioSettings>("PUT", "/api/admin/settings", s),

  removable: (path?: string) =>
    req<{ path: string | null; entries: { name: string; path: string; dir?: boolean; size?: number }[] }>(
      "GET",
      `/api/removable${q({ path })}`,
    ),
  importRemovable: (paths: string[], folder: string, owner: string) =>
    req<{ file: string; ok: boolean; error?: string }[]>("POST", "/api/removable/import", { paths, folder, owner }),
};

export function thumbUrl(a: { id: string; revision: number }, big = false): string {
  return `/api/assets/${a.id}/${big ? "preview" : "thumb"}.webp?rev=${a.revision}`;
}
