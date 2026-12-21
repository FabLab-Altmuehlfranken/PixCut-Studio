<script lang="ts">
  import { api } from "../lib/api";
  import { BG_DEFAULTS, CUT_DEFAULTS, CUT_PRESETS, SHAPES } from "../lib/defaults";
  import { num, t, type Msg } from "../lib/i18n.svelte";
  import { studio } from "../lib/state.svelte";
  import type { Asset, AssetSettings, BackgroundSettings, CutPath, CutSettings } from "../lib/types";
  import Modal from "./Modal.svelte";

  let { assetId }: { assetId: string } = $props();

  const BG_MODES: [BackgroundSettings["mode"], Msg][] = [
    ["auto", "Auto"],
    ["none", "Keep all"],
    ["alpha", "Transparency"],
    ["wand", "Magic wand"],
  ];
  function modeLabel(mode: string | undefined): string {
    const m = BG_MODES.find(([k]) => k === mode);
    return m ? t(m[1]) : (mode ?? t("Auto"));
  }

  let asset = $state<Asset | null>(null);
  let name = $state("");
  let bg = $state<BackgroundSettings>({ ...BG_DEFAULTS });
  let cut = $state<CutSettings>({ ...CUT_DEFAULTS });
  let cutSource = $state<AssetSettings["cut_source"]>("auto");
  let defaultWidth = $state<number | null>(null);
  let previewUrl = $state<string | null>(null);
  let cutPath = $state<CutPath | null>(null);
  let showOriginal = $state(false);
  let loading = $state(false);
  let saving = $state(false);
  let seedMode = $state<"remove" | "keep">("remove");
  let cutfileInput: HTMLInputElement | undefined = $state();

  const width = $derived(defaultWidth ?? asset?.default_width_mm ?? 50);
  const heightMm = $derived(width * (asset?.aspect ?? 1));
  const settings = $derived<AssetSettings>({
    background: $state.snapshot(bg) as BackgroundSettings,
    cut: $state.snapshot(cut) as CutSettings,
    cut_source: cutSource,
    default_width_mm: defaultWidth,
  });
  const usesFileCut = $derived(!!asset?.file_cut && cutSource !== "trace");
  const pad = $derived(Math.max(4, Math.abs(cut.offset_mm) + 3));

  async function load() {
    const a = await api.asset(assetId);
    asset = a;
    name = a.name;
    bg = { ...BG_DEFAULTS, ...a.settings.background } as BackgroundSettings;
    cut = { ...CUT_DEFAULTS, ...a.settings.cut } as CutSettings;
    cutSource = a.settings.cut_source;
    defaultWidth = a.settings.default_width_mm;
  }
  load().catch((e) => {
    studio.error(e);
    studio.editAssetId = null;
  });

  // live preview, debounced; background image only when its settings change
  let timer: number | undefined;
  let lastBg = "";
  let reqId = 0;
  $effect(() => {
    const s = settings;
    const w = width;
    if (!asset) return;
    clearTimeout(timer);
    timer = window.setTimeout(async () => {
      const id = ++reqId;
      loading = true;
      try {
        const bgKey = JSON.stringify(s.background);
        const jobs: Promise<unknown>[] = [api.previewCutline(assetId, s, w).then((c) => id === reqId && (cutPath = c))];
        if (bgKey !== lastBg) {
          lastBg = bgKey;
          jobs.push(
            api.previewBackground(assetId, s).then((blob) => {
              if (id !== reqId) return;
              if (previewUrl) URL.revokeObjectURL(previewUrl);
              previewUrl = URL.createObjectURL(blob);
            }),
          );
        }
        await Promise.all(jobs);
      } catch (e) {
        studio.error(e);
      } finally {
        if (id === reqId) loading = false;
      }
    }, 250);
  });

  $effect(() => () => {
    if (previewUrl) URL.revokeObjectURL(previewUrl);
  });

  function onPreviewClick(ev: MouseEvent) {
    if (bg.mode !== "wand" || showOriginal) return;
    const svg = ev.currentTarget as SVGSVGElement;
    const pt = new DOMPoint(ev.clientX, ev.clientY).matrixTransform(svg.getScreenCTM()!.inverse());
    const fx = pt.x / width;
    const fy = pt.y / heightMm;
    if (fx < 0 || fx > 1 || fy < 0 || fy > 1) return;
    const p: [number, number] = [+fx.toFixed(4), +fy.toFixed(4)];
    if (seedMode === "keep" || ev.shiftKey) bg.keep_seeds = [...bg.keep_seeds, p];
    else bg.seeds = [...bg.seeds, p];
  }

  function applyPreset(values: Partial<CutSettings>) {
    cut = { ...cut, ...values, shape: cut.shape === "none" || cut.shape === "frame" ? "contour" : cut.shape };
  }

  const activePreset = $derived(
    CUT_PRESETS.find((p) => Object.entries(p.values).every(([k, v]) => (cut as any)[k] === v))?.key ?? null,
  );

  async function save() {
    if (!asset) return;
    saving = true;
    try {
      await api.patchAsset(asset.id, { name, settings });
      await studio.loadLibrary();
      studio.toast(t("Image settings saved."), "ok");
      studio.editAssetId = null;
    } catch (e) {
      studio.error(e);
    } finally {
      saving = false;
    }
  }

  async function attachCutfile(files: FileList | null) {
    if (!files?.length || !asset) return;
    try {
      asset = { ...(await api.attachCutfile(asset.id, files[0])), background_mode: asset.background_mode };
      cutSource = "auto";
      lastBg = "";
      await studio.loadLibrary();
      studio.toast(t("Cutline file attached."), "ok");
    } catch (e) {
      studio.error(e);
    }
  }

  async function removeCutfile() {
    if (!asset) return;
    try {
      asset = await api.removeCutfile(asset.id);
      await studio.loadLibrary();
    } catch (e) {
      studio.error(e);
    }
  }
</script>

<Modal title="{t("Image settings")}{asset ? ` · ${asset.name}` : ''}" wide onclose={() => (studio.editAssetId = null)}>
  {#if asset}
    <div class="editor">
      <div class="preview" class:wand={bg.mode === "wand" && !showOriginal}>
        <svg
          viewBox="{-pad} {-pad} {width + 2 * pad} {heightMm + 2 * pad}"
          onclick={onPreviewClick}
          role="presentation"
        >
          {#if showOriginal}
            <image href="/api/assets/{asset.id}/source.webp" x="0" y="0" width={width} height={heightMm} preserveAspectRatio="none" />
          {:else if previewUrl}
            {#if cut.border_color && cutPath?.path}
              <path d={cutPath.path} fill={cut.border_color} />
            {/if}
            <image href={previewUrl} x="0" y="0" width={width} height={heightMm} preserveAspectRatio="none" />
          {/if}
          {#if cutPath?.path && !showOriginal}
            <path class="cutline" d={cutPath.path} />
          {/if}
          {#if bg.mode === "wand" && !showOriginal}
            {#each bg.seeds as [x, y], i (i)}
              <circle class="seed remove" cx={x * width} cy={y * heightMm} r={Math.max(0.8, width / 80)} />
            {/each}
            {#each bg.keep_seeds as [x, y], i (i)}
              <circle class="seed keep" cx={x * width} cy={y * heightMm} r={Math.max(0.8, width / 80)} />
            {/each}
          {/if}
        </svg>
        <div class="preview-bar">
          <label class="check"><input type="checkbox" bind:checked={showOriginal} /> {t("Show original")}</label>
          <span class="muted">{num(width, 1)} × {num(heightMm, 1)} mm{loading ? ` · ${t("updating…")}` : ""}</span>
        </div>
      </div>

      <div class="controls">
        <label class="field">{t("Name")} <input bind:value={name} maxlength="120" /></label>
        <label class="field"
          >{t("Default size")}
          <span class="unit"
            ><input
              type="number"
              min="5"
              max="400"
              step="1"
              value={width}
              onchange={(e) => {
                const n = parseFloat(e.currentTarget.value);
                defaultWidth = Number.isFinite(n) && n >= 5 ? n : null;
              }}
            /> {t("mm wide")}</span
          >
        </label>

        <fieldset>
          <legend>{t("Background")}</legend>
          <div class="seg">
            {#each BG_MODES as [k, l] (k)}
              <button class:on={bg.mode === k} onclick={() => (bg.mode = k)}>{t(l)}</button>
            {/each}
          </div>
          {#if bg.mode === "auto"}
            <p class="hint">
              {t("Uses the image's transparency, or removes a plain-coloured border background (currently: {mode}).", {
                mode: modeLabel(asset.background_mode),
              })}
            </p>
          {/if}
          {#if bg.mode === "wand" || (bg.mode === "auto" && asset.background_mode === "wand")}
            <label class="field">{t("Tolerance")} <input type="range" min="1" max="60" step="1" bind:value={bg.tolerance} /> <span class="val">{bg.tolerance}</span></label>
            <label class="field">{t("Edge softness")} <input type="range" min="0" max="20" step="1" bind:value={bg.softness} /> <span class="val">{bg.softness}</span></label>
          {/if}
          {#if bg.mode === "wand"}
            <label class="check"><input type="checkbox" bind:checked={bg.from_border} /> {t("Remove the colour around the edges")}</label>
            <label class="check"><input type="checkbox" bind:checked={bg.contiguous} /> {t("Only connected areas")}</label>
            <div class="seeds">
              <span>{t("Click the preview to")}</span>
              <div class="seg small">
                <button class:on={seedMode === "remove"} onclick={() => (seedMode = "remove")}>{t("remove")}</button>
                <button class:on={seedMode === "keep"} onclick={() => (seedMode = "keep")}>{t("keep")}</button>
              </div>
              <span>{t("an area")}</span>
              {#if bg.seeds.length || bg.keep_seeds.length}
                <button class="ghost small" onclick={() => ((bg.seeds = []), (bg.keep_seeds = []))}>{t("clear points")}</button>
              {/if}
            </div>
          {/if}
          {#if bg.mode !== "none"}
            <label class="field">{t("Shrink edge")} <input type="range" min="0" max="6" step="0.5" bind:value={bg.shrink_px} /> <span class="val">{num(bg.shrink_px)} px</span></label>
          {/if}
        </fieldset>

        <fieldset>
          <legend>{t("Cutline")}</legend>
          {#if asset.file_cut}
            <label class="field"
              >{t("Source")}
              <select bind:value={cutSource}>
                <option value="auto">{asset.has_cutfile ? t("From attached cut file") : t("From the SVG")}</option>
                <option value="trace">{t("Trace automatically")}</option>
              </select>
            </label>
          {/if}
          {#if asset.kind === "raster"}
            <div class="row wrap">
              <button class="small" onclick={() => cutfileInput?.click()} title={t("An SVG with the same page size as the image; its paths become the cutline")}>
                {asset.has_cutfile ? t("Replace cutline SVG…") : t("Attach cutline SVG…")}
              </button>
              {#if asset.has_cutfile}<button class="ghost small" onclick={removeCutfile}>{t("Remove cut file")}</button>{/if}
              <input bind:this={cutfileInput} type="file" accept=".svg,image/svg+xml" hidden onchange={(e) => attachCutfile(e.currentTarget.files)} />
            </div>
          {/if}

          {#if !usesFileCut}
            <label class="field"
              >{t("Shape")}
              <select bind:value={cut.shape}>
                {#each SHAPES as s (s.key)}<option value={s.key}>{t(s.label)}</option>{/each}
              </select>
            </label>
            {#if cut.shape === "contour"}
              <div class="presets">
                {#each CUT_PRESETS as p (p.key)}
                  <button class:on={activePreset === p.key} onclick={() => applyPreset(p.values)} title={t(p.hint)}>{t(p.label)}</button>
                {/each}
              </div>
            {/if}
            {#if cut.shape !== "none"}
              <label class="field"
                >{t("Border")} <input type="range" min={cut.shape === "frame" ? -5 : 0} max="8" step="0.25" bind:value={cut.offset_mm} />
                <span class="val">{num(cut.offset_mm)} mm</span></label
              >
              <label class="check" title={t("The mm values here apply at the default size. Smaller or larger stickers get a proportionally thinner or thicker border; the sheet check warns when it gets thinner than 0.5 mm.")}>
                <input type="checkbox" bind:checked={cut.scale_with_size} /> {t("Scale border with sticker size")}
              </label>
              <p class="hint">
                {cut.scale_with_size
                  ? t("Values are for {mm} mm wide; at half the size the border is half as thick.", { mm: num(width, 0) })
                  : t("Same border, rounding and smoothing at every sticker size.")}
              </p>
            {/if}
            {#if cut.shape === "contour"}
              <label class="field" title={t("Fills in notches narrower than about twice this")}
                >{t("Rounding")} <input type="range" min="0" max="15" step="0.5" bind:value={cut.rounding_mm} /> <span class="val">{num(cut.rounding_mm)} mm</span></label
              >
              <label class="field" title={t("Removes waviness: larger values give a calmer outline")}
                >{t("Smoothing")} <input type="range" min="0" max="15" step="0.5" bind:value={cut.smooth_mm} /> <span class="val">{num(cut.smooth_mm)} mm</span></label
              >
              <label class="check" title={t("One sticker for all parts of the image instead of cutting each part (e.g. each letter) separately")}>
                <input type="checkbox" bind:checked={cut.merge} /> {t("Merge parts into one sticker")}
              </label>
              {#if cut.merge}
                <label class="field">{t("Merge gaps up to")} <input type="range" min="0" max="20" step="0.5" bind:value={cut.merge_mm} /> <span class="val">{num(cut.merge_mm)} mm</span></label>
                <label class="check" title={t("Lines of lettering get one calm outline with a flat baseline instead of following every letter")}>
                  <input type="checkbox" bind:checked={cut.text_blocks} /> {t("Enclose lines of text as one block")}
                </label>
              {/if}
              <label class="check"><input type="checkbox" bind:checked={cut.fill_holes} /> {t("No inner cuts (fill holes)")}</label>
            {/if}
            {#if cut.shape === "rounded_rect" || cut.shape === "frame"}
              <label class="field">{t("Corner radius")} <input type="range" min="0" max="20" step="0.5" bind:value={cut.corner_radius_mm} /> <span class="val">{num(cut.corner_radius_mm)} mm</span></label>
            {/if}
          {/if}
          {#if cut.shape !== "none"}
            <label class="field"
              >{t("Border colour")}
              <span class="row">
                <input type="checkbox" checked={!!cut.border_color} onchange={(e) => (cut.border_color = e.currentTarget.checked ? "#ffffff" : null)} />
                {#if cut.border_color}<input type="color" bind:value={cut.border_color} />{:else}<span class="muted">{t("paper")}</span>{/if}
              </span>
            </label>
          {/if}
        </fieldset>
      </div>
    </div>
  {:else}
    <p class="muted">{t("Loading…")}</p>
  {/if}

  {#snippet footer()}
    <button onclick={() => (studio.editAssetId = null)}>{t("Cancel")}</button>
    <button class="primary" disabled={!asset || saving} onclick={save}>{saving ? t("Saving…") : t("Save")}</button>
  {/snippet}
</Modal>

<style>
  .editor {
    display: flex;
    gap: 18px;
    min-height: 0;
    height: min(72vh, 760px);
  }
  .preview {
    flex: 1;
    min-width: 0;
    display: flex;
    flex-direction: column;
    background: var(--checker);
    border-radius: 10px;
    border: 1px solid var(--border);
    overflow: hidden;
  }
  .preview svg {
    flex: 1;
    min-height: 0;
    width: 100%;
  }
  .preview.wand svg {
    cursor: crosshair;
  }
  .preview-bar {
    display: flex;
    justify-content: space-between;
    padding: 6px 10px;
    background: var(--panel);
    border-top: 1px solid var(--border);
    font-size: 13px;
  }
  .cutline {
    fill: none;
    stroke: #e11d48;
    stroke-width: 2px;
    vector-effect: non-scaling-stroke;
  }
  .seed {
    stroke: #fff;
    stroke-width: 2px;
    vector-effect: non-scaling-stroke;
  }
  .seed.remove {
    fill: #dc2626;
  }
  .seed.keep {
    fill: #16a34a;
  }
  .controls {
    width: 360px;
    overflow-y: auto;
    display: flex;
    flex-direction: column;
    gap: 10px;
    padding-right: 4px;
  }
  fieldset {
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 8px 12px 12px;
    display: flex;
    flex-direction: column;
    gap: 8px;
  }
  legend {
    font-weight: 600;
    padding: 0 4px;
  }
  .field {
    display: grid;
    grid-template-columns: 110px 1fr auto;
    align-items: center;
    gap: 8px;
    font-size: 13px;
  }
  .field select,
  .field input:not([type="range"]):not([type="checkbox"]):not([type="color"]) {
    grid-column: 2 / 4;
  }
  .unit {
    grid-column: 2 / 4;
    display: flex;
    gap: 6px;
    align-items: center;
    color: var(--muted);
  }
  .unit input {
    width: 80px;
  }
  .val {
    min-width: 48px;
    text-align: right;
    color: var(--muted);
    font-variant-numeric: tabular-nums;
  }
  .check {
    display: flex;
    gap: 8px;
    align-items: center;
    font-size: 13px;
  }
  .hint {
    margin: 0;
    font-size: 12px;
    color: var(--muted);
  }
  .seg,
  .presets {
    display: flex;
    border: 1px solid var(--border);
    border-radius: 7px;
    overflow: hidden;
  }
  .seg button,
  .presets button {
    flex: 1;
    border: none;
    border-radius: 0;
    background: var(--panel);
    padding: 6px 4px;
    font-size: 12.5px;
  }
  .seg button + button,
  .presets button + button {
    border-left: 1px solid var(--border);
  }
  .seg button.on,
  .presets button.on {
    background: var(--accent);
    color: #fff;
  }
  .seg.small {
    display: inline-flex;
  }
  .seeds {
    display: flex;
    gap: 6px;
    align-items: center;
    flex-wrap: wrap;
    font-size: 13px;
  }
</style>
