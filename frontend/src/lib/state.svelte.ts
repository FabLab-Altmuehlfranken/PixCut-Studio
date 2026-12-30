import { api, ApiError } from "./api";
import { i18n, serverText, setLang, t, tn, type Lang } from "./i18n.svelte";
import type { Asset, CutPath, Folder, Info, Issue, Job, Media, Placement, Sheet } from "./types";

export type View = "editor" | "queue" | "staff";
export type SaveState = "new" | "saved" | "dirty" | "saving" | "conflict" | "error";

export interface Toast {
  id: number;
  kind: "info" | "error" | "ok";
  text: string;
}

const LS_USER = "pixcut.user";
const LS_DRAFT = "pixcut.draft";
const HISTORY_MAX = 100;

const ADJECTIVES = ["Happy", "Sunny", "Brave", "Clever", "Cosy", "Curious", "Fuzzy", "Gentle", "Jolly", "Lucky",
  "Mellow", "Nimble", "Plucky", "Quiet", "Rapid", "Shiny", "Swift", "Tiny", "Witty", "Zesty"];
const ANIMALS = ["Otter", "Badger", "Fox", "Owl", "Panda", "Koala", "Lynx", "Heron", "Gecko", "Puffin",
  "Walrus", "Beaver", "Falcon", "Moose", "Hedgehog", "Lemur", "Raven", "Squid", "Tapir", "Yak"];

// German adjectives take the animal's gender: Flinker Fuchs, Flinke Eule, Flinkes Reh
const ADJECTIVES_DE = ["Fröhlich", "Sonnig", "Mutig", "Schlau", "Gemütlich", "Neugierig", "Flauschig", "Sanft", "Lustig",
  "Glücklich", "Flink", "Tapfer", "Still", "Schnell", "Glänzend", "Winzig", "Witzig", "Spritzig", "Munter", "Freundlich"];
const ANIMALS_DE: [string, "er" | "e" | "es"][] = [["Otter", "er"], ["Dachs", "er"], ["Fuchs", "er"], ["Eule", "e"],
  ["Panda", "er"], ["Koala", "er"], ["Luchs", "er"], ["Reiher", "er"], ["Gecko", "er"], ["Robbe", "e"], ["Walross", "es"],
  ["Biber", "er"], ["Falke", "er"], ["Elch", "er"], ["Igel", "er"], ["Lemur", "er"], ["Rabe", "er"], ["Krake", "e"],
  ["Reh", "es"], ["Eichhörnchen", "es"]];

/** A friendly random display name. It is only a label: what you own is tied
 * to this browser by a secret cookie, not to the name. */
export function randomName(): string {
  const pick = <T,>(xs: T[]) => xs[Math.floor(Math.random() * xs.length)];
  const number = 10 + Math.floor(Math.random() * 90);
  if (i18n.lang === "de") {
    const [animal, ending] = pick(ANIMALS_DE);
    return `${pick(ADJECTIVES_DE)}${ending} ${animal} ${number}`;
  }
  return `${pick(ADJECTIVES)} ${pick(ANIMALS)} ${number}`;
}

function initialName(): string {
  let name = localStorage.getItem(LS_USER) || "";
  if (!name) {
    name = randomName();
    localStorage.setItem(LS_USER, name);
  }
  return name;
}

export function uid(): string {
  // not crypto.randomUUID(): browsers only offer it on HTTPS or localhost,
  // and LAN devices reach the kiosk over plain HTTP
  const b = crypto.getRandomValues(new Uint8Array(6));
  return Array.from(b, (x) => x.toString(16).padStart(2, "0")).join("");
}

export function emptySheet(info: Info | null): Sheet {
  return {
    media: info?.media[0]?.key ?? "sticker_4x7",
    material: info?.materials.find((m) => m.loaded)?.id ?? "standard",
    placements: [],
    spacing_mm: info?.default_spacing_mm ?? 2,
    background: null,
    sticker_max_width_mm: null,
    sticker_max_height_mm: null,
  };
}

class Studio {
  info = $state<Info | null>(null);
  user = $state(initialName());
  view = $state<View>("editor");
  toasts = $state<Toast[]>([]);
  editAssetId = $state<string | null>(null); // asset editor dialog
  dialog = $state<"drafts" | "submit" | "usb" | "name" | "preview" | "about" | null>(null);

  // library
  folders = $state<Folder[]>([]);
  assets = $state<Asset[]>([]);
  folder = $state<string | null>(null); // null = all images
  search = $state("");
  assetsById = $derived(new Map(this.assets.map((a) => [a.id, a])));

  // the sheet being edited
  draftId = $state<string | null>(null);
  draftName = $state<string>(t("Untitled sheet"));
  draftOwner = $state("");
  draftVersion = $state(0);
  sheet = $state<Sheet>(emptySheet(null));
  selection = $state<string[]>([]);
  issues = $state<Issue[]>([]);
  saveState = $state<SaveState>("new");
  busy = $state<string | null>(null); // blocking operation label

  // undo / redo
  private undoStack: string[] = [];
  private redoStack: string[] = [];
  private coalesceKey: string | null = null;
  canUndo = $state(false);
  canRedo = $state(false);

  // queue
  jobs = $state<Job[]>([]);

  // cutline cache: key -> path
  cuts = $state<Record<string, CutPath>>({});
  private inflight = new Set<string>();

  private saveTimer: number | undefined;
  private checkTimer: number | undefined;
  private checkAbort: AbortController | null = null;
  private changes = 0;
  private toastId = 0;

  media: Media | undefined = $derived(this.info?.media.find((m) => m.key === this.sheet.media));
  /** The sheet's material; undefined if it is not cut or the material is not offered. */
  material = $derived(this.media?.can_cut ? this.info?.materials.find((m) => m.id === this.sheet.material) : undefined);
  selected: Placement[] = $derived(this.sheet.placements.filter((p) => this.selection.includes(p.id)));
  issueIndex = $derived.by(() => {
    const m = new Map<string, "error" | "warning">();
    for (const i of this.issues)
      for (const id of i.placements) if (m.get(id) !== "error") m.set(id, i.level);
    return m;
  });
  myActiveJobs = $derived(
    this.jobs.filter((j) => j.mine && ["pending", "queued", "printing"].includes(j.status)),
  );

  // ------------------------------------------------------------------ boot
  async init() {
    this.info = await api.info();
    this.changes = this.info.changes;
    this.sheet = emptySheet(this.info);
    const hash = location.hash.replace("#", "");
    if (hash === "queue" || hash === "staff") this.view = hash;
    // A staff login lives only while the Staff tab is open: a kiosk session
    // left behind (reload, back button) must not be reusable by the next person.
    if (this.view !== "staff") void this.staffLogout();
    window.addEventListener("hashchange", () => {
      const h = location.hash.replace("#", "");
      this.setView(h === "queue" || h === "staff" ? h : "editor");
    });
    await Promise.all([this.loadLibrary(), this.loadJobs()]);
    const last = localStorage.getItem(LS_DRAFT);
    if (last) {
      try {
        await this.openDraft(last);
      } catch {
        localStorage.removeItem(LS_DRAFT);
      }
    }
    this.watch();
    window.addEventListener("beforeunload", () => this.flushSave());
  }

  setView(v: View) {
    const leavingStaff = this.view === "staff" && v !== "staff";
    this.view = v;
    history.replaceState(null, "", v === "editor" ? location.pathname : `#${v}`);
    if (leavingStaff) void this.staffLogout();
  }

  /** End the staff session (if any). Called whenever the Staff tab is left. */
  async staffLogout() {
    if (!this.info?.staff) return;
    try {
      await api.logout();
    } finally {
      await this.refreshAll(); // hide again what only staff may see
    }
  }

  setLanguage(lang: Lang) {
    // a sheet that is not saved yet and still has the default name follows the language
    const unnamed = !this.draftId && this.draftName === t("Untitled sheet");
    setLang(lang);
    if (unnamed) this.draftName = t("Untitled sheet");
  }

  setUser(name: string) {
    this.user = name.trim().slice(0, 64) || randomName();
    localStorage.setItem(LS_USER, this.user);
  }

  /** Open the image settings, or, for a shared image this browser may not
   * change, offer to make a private copy (and use it on the current sheet). */
  async editAsset(a: Asset) {
    if (a.editable) {
      this.editAssetId = a.id;
      return;
    }
    if (!confirm(t("“{name}” is shared with everyone, so only staff at the kiosk can change it.\n\nMake your own copy to edit? Stickers of it on this sheet will use your copy.", { name: a.name }))) return;
    try {
      const copy = await api.duplicateAsset(a.id, this.user, t("copy"));
      if (this.sheet.placements.some((p) => p.asset_id === a.id))
        this.mutate((s) => {
          for (const p of s.placements) if (p.asset_id === a.id) p.asset_id = copy.id;
        });
      await this.loadLibrary();
      this.editAssetId = copy.id;
    } catch (e) {
      this.error(e);
    }
  }

  toast(text: string, kind: Toast["kind"] = "info", ms = 4000) {
    const id = ++this.toastId;
    this.toasts.push({ id, kind, text });
    setTimeout(() => (this.toasts = this.toasts.filter((t) => t.id !== id)), ms);
  }

  error(e: unknown) {
    const msg = e instanceof Error ? e.message : String(e);
    this.toast(serverText(msg), "error", 7000);
  }

  async refreshInfo() {
    this.info = await api.info();
  }

  /** Everything whose content depends on who is asking and on the settings. */
  async refreshAll() {
    await Promise.all([this.refreshInfo(), this.loadLibrary(), this.loadJobs()]);
  }

  // ------------------------------------------------------------------ live updates
  private async watch() {
    for (;;) {
      try {
        const r = await api.changes(this.changes);
        if (r.changes !== this.changes) {
          this.changes = r.changes;
          await this.refreshAll();
        }
      } catch {
        await new Promise((r) => setTimeout(r, 3000));
      }
    }
  }

  async loadLibrary() {
    const [folders, assets] = await Promise.all([api.folders(), api.assets(null, true)]);
    this.folders = folders;
    this.assets = assets;
  }

  async loadJobs() {
    this.jobs = await api.jobs();
  }

  // ------------------------------------------------------------------ cutlines
  cutKey(assetId: string, width: number): string {
    const a = this.assetsById.get(assetId);
    return `${assetId}:${a?.revision ?? 0}:${width.toFixed(1)}`;
  }

  /** Cut path for a placement; falls back to a scaled cached path while loading. */
  cutFor(p: Placement): { path: string; scale: number } | null {
    const key = this.cutKey(p.asset_id, p.width);
    const hit = this.cuts[key];
    if (hit) return { path: hit.path, scale: 1 };
    this.fetchCut(p.asset_id, p.width, key);
    const prefix = key.slice(0, key.lastIndexOf(":") + 1);
    let best: CutPath | null = null;
    for (const [k, v] of Object.entries(this.cuts)) {
      if (k.startsWith(prefix) && (!best || Math.abs(v.width_mm - p.width) < Math.abs(best.width_mm - p.width))) best = v;
    }
    return best ? { path: best.path, scale: p.width / best.width_mm } : null;
  }

  private fetchCut(assetId: string, width: number, key: string) {
    if (this.inflight.has(key)) return;
    this.inflight.add(key);
    // debounce: resizing fires many widths; only fetch the one that settles
    setTimeout(async () => {
      try {
        const cur = this.sheet.placements.some((p) => this.cutKey(p.asset_id, p.width) === key);
        if (!cur) return;
        this.cuts[key] = await api.cutline(assetId, width);
      } catch {
        /* asset deleted or invalid; ignore */
      } finally {
        this.inflight.delete(key);
      }
    }, 120);
  }

  // ------------------------------------------------------------------ sheet mutations
  private snapshot(): string {
    return JSON.stringify(this.sheet);
  }

  /** Apply a change to the sheet with undo support. Calls sharing a
   * ``coalesce`` key (e.g. one drag) produce a single undo step. */
  mutate(fn: (s: Sheet) => void, coalesce: string | null = null) {
    if (coalesce === null || coalesce !== this.coalesceKey) {
      this.undoStack.push(this.snapshot());
      if (this.undoStack.length > HISTORY_MAX) this.undoStack.shift();
      this.redoStack = [];
    }
    this.coalesceKey = coalesce;
    fn(this.sheet);
    this.afterChange();
  }

  endCoalesce() {
    this.coalesceKey = null;
  }

  undo() {
    const prev = this.undoStack.pop();
    if (!prev) return;
    this.redoStack.push(this.snapshot());
    this.sheet = JSON.parse(prev);
    this.coalesceKey = null;
    this.afterChange();
  }

  redo() {
    const next = this.redoStack.pop();
    if (!next) return;
    this.undoStack.push(this.snapshot());
    this.sheet = JSON.parse(next);
    this.coalesceKey = null;
    this.afterChange();
  }

  private afterChange() {
    this.canUndo = this.undoStack.length > 0;
    this.canRedo = this.redoStack.length > 0;
    const ids = new Set(this.sheet.placements.map((p) => p.id));
    if (this.selection.some((id) => !ids.has(id))) this.selection = this.selection.filter((id) => ids.has(id));
    if (this.saveState !== "conflict") this.saveState = "dirty";
    this.scheduleSave();
    this.scheduleCheck();
  }

  private resetHistory() {
    this.undoStack = [];
    this.redoStack = [];
    this.canUndo = this.canRedo = false;
    this.coalesceKey = null;
  }

  // ------------------------------------------------------------------ placement helpers
  /** Width for a sticker of this aspect under the sheet's sticker size, or
   *  null when the sheet has none. Fits inside both limits when both are set. */
  sheetStickerWidth(aspect: number): number | null {
    const mw = this.sheet.sticker_max_width_mm || null;
    const mh = this.sheet.sticker_max_height_mm || null;
    if (!mw && !mh) return null;
    let w = mw ?? Infinity;
    if (mh) w = Math.min(w, mh / aspect);
    return Math.floor(w * 10) / 10; // round down so it never exceeds a limit
  }

  /** Resize stickers (the selection, or all) to the sheet's sticker size,
   *  keeping each sticker's centre. */
  applySheetSize(onlySelected: boolean) {
    const sel = new Set(this.selection);
    let n = 0;
    this.mutate((s) => {
      for (const p of s.placements) {
        if (onlySelected && !sel.has(p.id)) continue;
        const a = this.assetsById.get(p.asset_id);
        const w = a ? this.sheetStickerWidth(a.aspect) : null;
        if (w && !p.locked && Math.abs(w - p.width) > 0.01) {
          p.width = w;
          n++;
        }
      }
    });
    this.toast(n ? tn(n, "Resized {n} sticker.", "Resized {n} stickers.") : t("All stickers already have this size."), "info");
  }

  addAsset(asset: Asset, at?: { x: number; y: number }): Placement {
    const m = this.media;
    const width = Math.min(this.sheetStickerWidth(asset.aspect) ?? asset.default_width_mm, (m?.width_mm ?? 100) - 10);
    const p: Placement = {
      id: uid(),
      asset_id: asset.id,
      x: at?.x ?? (m?.width_mm ?? 100) / 2,
      y: at?.y ?? (m?.height_mm ?? 170) / 2,
      width,
      rotation: 0,
      flip: false,
      locked: false,
    };
    this.mutate((s) => s.placements.push(p));
    this.selection = [p.id];
    return p;
  }

  /** Add a sticker and let the nester find a free spot for it. */
  async addAssetAuto(asset: Asset) {
    const p = this.addAsset(asset);
    try {
      // keep the sticker upright if it fits; rotate only when that is the only way
      let res = await api.arrange({ sheet: this.sheet, mode: "arrange", selection: [p.id], rotations: "none", time_budget_s: 0.5 });
      if (!res.placed)
        res = await api.arrange({ sheet: this.sheet, mode: "arrange", selection: [p.id], rotations: "90", time_budget_s: 0.5 });
      const np = res.sheet.placements.find((q) => q.id === p.id);
      if (np && res.placed) {
        this.mutate((s) => {
          const t = s.placements.find((q) => q.id === p.id);
          if (t) Object.assign(t, { x: np.x, y: np.y, rotation: np.rotation });
        }, `add-${p.id}`);
        this.endCoalesce();
      } else {
        this.toast(t("No free space left for this sticker; it was put in the middle."), "info");
      }
    } catch (e) {
      this.error(e);
    }
  }

  removeSelected() {
    const sel = new Set(this.selection);
    if (!sel.size) return;
    this.mutate((s) => (s.placements = s.placements.filter((p) => !sel.has(p.id))));
    this.selection = [];
  }

  duplicateSelected() {
    const copies: Placement[] = this.selected.map((p) => ({ ...p, id: uid(), x: p.x + 5, y: p.y + 5, locked: false }));
    if (!copies.length) return;
    this.mutate((s) => s.placements.push(...copies));
    this.selection = copies.map((c) => c.id);
  }

  updateSelected(fn: (p: Placement) => void, coalesce: string | null = null) {
    const sel = new Set(this.selection);
    this.mutate((s) => s.placements.filter((p) => sel.has(p.id)).forEach(fn), coalesce);
  }

  bringToFront() {
    const sel = new Set(this.selection);
    this.mutate((s) => (s.placements = [...s.placements.filter((p) => !sel.has(p.id)), ...s.placements.filter((p) => sel.has(p.id))]));
  }

  async autoArrange(rotations: string, mode: "arrange" | "fill", selectionOnly: boolean) {
    this.busy = mode === "fill" ? t("Filling sheet…") : t("Arranging…");
    try {
      const res = await api.arrange({
        sheet: this.sheet,
        mode,
        selection: selectionOnly ? this.selection : [],
        rotations,
        time_budget_s: rotations === "free" ? 8 : 4,
      });
      this.mutate((s) => {
        s.placements = res.sheet.placements;
      });
      if (mode === "fill") this.toast(res.added ? tn(res.added, "Added {n} sticker.", "Added {n} stickers.") : t("No more room on the sheet."), res.added ? "ok" : "info");
      else if (res.unplaced.length)
        this.toast(
          tn(
            res.unplaced.length,
            "{n} sticker did not fit and was moved below the sheet.",
            "{n} stickers did not fit and were moved below the sheet.",
          ),
          "error",
          7000,
        );
      else this.toast(tn(res.placed, "Arranged {n} sticker.", "Arranged {n} stickers."), "ok");
    } catch (e) {
      this.error(e);
    } finally {
      this.busy = null;
    }
  }

  // ------------------------------------------------------------------ checks
  private scheduleCheck() {
    clearTimeout(this.checkTimer);
    this.checkTimer = window.setTimeout(() => this.runCheck(), 250);
  }

  async runCheck() {
    this.checkAbort?.abort();
    const ctl = new AbortController();
    this.checkAbort = ctl;
    try {
      const r = await api.check(this.sheet, ctl.signal);
      if (!ctl.signal.aborted) this.issues = r.issues;
    } catch {
      /* aborted */
    }
  }

  // ------------------------------------------------------------------ drafts
  private scheduleSave() {
    clearTimeout(this.saveTimer);
    this.saveTimer = window.setTimeout(() => this.save(), 1200);
  }

  flushSave() {
    if (this.saveState === "dirty") {
      clearTimeout(this.saveTimer);
      void this.save();
    }
  }

  async save(): Promise<boolean> {
    if (this.saveState === "conflict" || this.saveState === "saving") return false;
    if (!this.draftId && !this.sheet.placements.length) return true;
    this.saveState = "saving";
    const sheet = $state.snapshot(this.sheet);
    try {
      if (!this.draftId) {
        const d = await api.createDraft(this.draftName, this.user, sheet);
        this.draftId = d.id;
        this.draftVersion = d.version;
        this.draftOwner = d.owner;
        localStorage.setItem(LS_DRAFT, d.id);
      } else {
        const d = await api.updateDraft(this.draftId, this.draftVersion, { sheet, name: this.draftName });
        this.draftVersion = d.version;
      }
      // a change may have happened while saving
      this.saveState = JSON.stringify(sheet) === this.snapshot() ? "saved" : "dirty";
      if (this.saveState === "dirty") this.scheduleSave();
      return true;
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) {
        this.saveState = "conflict";
        this.toast(t("Someone else changed this draft. Reload it or save your version as a copy."), "error", 9000);
      } else if (e instanceof ApiError && e.status === 404) {
        this.draftId = null;
        this.saveState = "dirty";
        this.scheduleSave();
      } else {
        this.saveState = "error";
        this.error(e);
      }
      return false;
    }
  }

  async rename(name: string) {
    this.draftName = name.trim() || t("Untitled sheet");
    if (this.draftId) {
      this.saveState = "dirty";
      await this.save();
    }
  }

  async openDraft(id: string) {
    await this.flushPending();
    const d = await api.draft(id);
    this.draftId = d.id;
    this.draftName = d.name;
    this.draftOwner = d.owner;
    this.draftVersion = d.version;
    this.sheet = { ...emptySheet(this.info), ...d.sheet, material: d.sheet.material ?? "standard" };
    this.selection = [];
    this.saveState = "saved";
    this.resetHistory();
    localStorage.setItem(LS_DRAFT, d.id);
    this.setView("editor");
    void this.runCheck();
  }

  async newDraft() {
    await this.flushPending();
    this.draftId = null;
    this.draftName = t("Untitled sheet");
    this.draftOwner = this.user;
    this.draftVersion = 0;
    this.sheet = emptySheet(this.info);
    this.selection = [];
    this.issues = [];
    this.saveState = "new";
    this.resetHistory();
    localStorage.removeItem(LS_DRAFT);
    this.setView("editor");
  }

  /** Resolve a save conflict by keeping the local version as a new draft. */
  async saveAsCopy() {
    this.draftId = null;
    this.draftName = t("{name} (copy)", { name: this.draftName });
    this.saveState = "dirty";
    await this.save();
  }

  async reloadDraft() {
    if (!this.draftId) return;
    this.saveState = "saved";
    await this.openDraft(this.draftId);
  }

  private async flushPending() {
    if (this.saveState === "dirty") {
      clearTimeout(this.saveTimer);
      await this.save();
    }
  }

  // ------------------------------------------------------------------ printing
  async submit(note: string): Promise<Job | null> {
    await this.flushPending();
    this.busy = t("Preparing print files…");
    try {
      const job = await api.submitJob({
        sheet: $state.snapshot(this.sheet),
        name: this.draftName,
        owner: this.user,
        note,
        draft_id: this.draftId,
      });
      await this.loadJobs();
      return job;
    } catch (e) {
      this.error(e);
      return null;
    } finally {
      this.busy = null;
    }
  }
}

export const studio = new Studio();
