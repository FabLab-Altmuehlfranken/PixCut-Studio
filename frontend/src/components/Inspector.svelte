<script lang="ts">
  import { thumbUrl } from "../lib/api";
  import { studio } from "../lib/state.svelte";

  let rotations = $state<"none" | "90" | "free">("90");

  const sel = $derived(studio.selected);
  const one = $derived(sel.length === 1 ? sel[0] : null);
  const asset = $derived(one ? studio.assetsById.get(one.asset_id) : null);
  const errors = $derived(studio.issues.filter((i) => i.level === "error"));
  const warnings = $derived(studio.issues.filter((i) => i.level === "warning"));

  function num(v: string): number | null {
    const n = parseFloat(v.replace(",", "."));
    return Number.isFinite(n) ? n : null;
  }

  function setWidth(v: string) {
    const n = num(v);
    if (n && n >= 5 && n <= 400) studio.updateSelected((p) => (p.width = +n.toFixed(1)));
  }

  function setHeight(v: string) {
    const n = num(v);
    if (!n || !one || !asset) return;
    const w = n / asset.aspect;
    if (w >= 5 && w <= 400) studio.updateSelected((p) => (p.width = +w.toFixed(1)));
  }

  function setScalePercent(v: string) {
    const n = num(v);
    if (!n || n < 5 || n > 1000) return;
    studio.updateSelected((p) => {
      const a = studio.assetsById.get(p.asset_id);
      if (a) p.width = +((a.default_width_mm * n) / 100).toFixed(1);
    });
  }

  function setPos(axis: "x" | "y", v: string) {
    const n = num(v);
    if (n !== null) studio.updateSelected((p) => (p[axis] = +n.toFixed(2)));
  }

  function setRotation(v: string) {
    const n = num(v);
    if (n !== null) studio.updateSelected((p) => (p.rotation = ((n % 360) + 360) % 360));
  }

  function rotateBy(d: number) {
    studio.updateSelected((p) => (p.rotation = (((p.rotation + d) % 360) + 360) % 360));
  }

  function clearSheet() {
    if (!studio.sheet.placements.length || !confirm("Remove all stickers from this sheet?")) return;
    studio.mutate((s) => (s.placements = []));
  }

  function selectIssue(ids: string[]) {
    if (ids.length) studio.selection = ids;
  }
</script>

<aside class="inspector panel">
  {#if sel.length}
    <section>
      <h3>{sel.length === 1 ? "Sticker" : `${sel.length} stickers`}</h3>
      {#if one && asset}
        <div class="asset-head">
          <img src={thumbUrl(asset)} alt="" />
          <div>
            <div class="name">{asset.name}</div>
            <button class="link" onclick={() => studio.editAsset(asset)}>Background &amp; cutline…</button>
          </div>
        </div>
        <div class="fields">
          <label>Width <span class="unit-input"><input type="number" step="0.5" min="5" value={one.width} onchange={(e) => setWidth(e.currentTarget.value)} /> mm</span></label>
          <label>Height <span class="unit-input"><input type="number" step="0.5" min="5" value={(one.width * asset.aspect).toFixed(1)} onchange={(e) => setHeight(e.currentTarget.value)} /> mm</span></label>
          <label>X <span class="unit-input"><input type="number" step="0.5" value={one.x.toFixed(1)} onchange={(e) => setPos("x", e.currentTarget.value)} /> mm</span></label>
          <label>Y <span class="unit-input"><input type="number" step="0.5" value={one.y.toFixed(1)} onchange={(e) => setPos("y", e.currentTarget.value)} /> mm</span></label>
          <label>Rotation <span class="unit-input"><input type="number" step="15" value={one.rotation} onchange={(e) => setRotation(e.currentTarget.value)} /> °</span></label>
        </div>
      {:else}
        <div class="fields">
          <label>Scale <span class="unit-input"><input type="number" step="5" min="5" placeholder="100" onchange={(e) => setScalePercent(e.currentTarget.value)} /> % of default</span></label>
          {#if sel.length > 1}
            <label>Width <span class="unit-input"><input type="number" step="0.5" min="5" placeholder="mixed" onchange={(e) => setWidth(e.currentTarget.value)} /> mm</span></label>
          {/if}
        </div>
      {/if}
      <div class="row wrap">
        <button class="small" onclick={() => rotateBy(-90)} title="Rotate left (Shift+R)">⟲ 90°</button>
        <button class="small" onclick={() => rotateBy(90)} title="Rotate right (R)">⟳ 90°</button>
        <button class="small" onclick={() => studio.updateSelected((p) => (p.flip = !p.flip))} title="Mirror horizontally">⇋ Flip</button>
        <button
          class="small"
          onclick={() => {
            const lock = !sel.every((p) => p.locked);
            studio.updateSelected((p) => (p.locked = lock));
          }}
          title="Locked stickers stay put during auto-arrange"
        >
          {sel.every((p) => p.locked) ? "🔒 Unlock" : "🔓 Lock"}
        </button>
      </div>
      <div class="row wrap">
        <button class="small" onclick={() => studio.duplicateSelected()} title="Ctrl+D">Duplicate</button>
        <button class="small" onclick={() => studio.bringToFront()}>To front</button>
        <button class="small danger" onclick={() => studio.removeSelected()} title="Delete">Remove</button>
      </div>
    </section>
  {/if}

  <section>
    <h3>Sheet</h3>
    <div class="fields">
      <label
        >Paper
        <select
          value={studio.sheet.media}
          onchange={(e) => {
            const v = e.currentTarget.value;
            studio.mutate((s) => (s.media = v));
          }}
        >
          {#each studio.info?.media ?? [] as m (m.key)}
            <option value={m.key}>{m.label}</option>
          {/each}
        </select>
      </label>
      <label
        >Gap between stickers
        <span class="unit-input"
          ><input
            type="number"
            min="0"
            max="20"
            step="0.5"
            value={studio.sheet.spacing_mm}
            onchange={(e) => {
              const n = num(e.currentTarget.value);
              if (n !== null && n >= 0 && n <= 20) studio.mutate((s) => (s.spacing_mm = n));
            }}
          /> mm</span
        >
      </label>
      <label title="Stickers added to this sheet get this size; either value alone fixes width or height, both make stickers fit inside"
        >Sticker size
        <span class="size-pair">
          <input
            type="number"
            min="5"
            max="180"
            step="1"
            placeholder="width"
            aria-label="Maximum sticker width in mm"
            value={studio.sheet.sticker_max_width_mm ?? ""}
            onchange={(e) => {
              const n = num(e.currentTarget.value);
              studio.mutate((s) => (s.sticker_max_width_mm = n !== null && n > 0 ? n : null));
            }}
          />
          ×
          <input
            type="number"
            min="5"
            max="180"
            step="1"
            placeholder="height"
            aria-label="Maximum sticker height in mm"
            value={studio.sheet.sticker_max_height_mm ?? ""}
            onchange={(e) => {
              const n = num(e.currentTarget.value);
              studio.mutate((s) => (s.sticker_max_height_mm = n !== null && n > 0 ? n : null));
            }}
          />
          mm
        </span>
      </label>
      {#if studio.sheet.sticker_max_width_mm || studio.sheet.sticker_max_height_mm}
        <div class="size-hint">
          <span class="muted"
            >New stickers get this size{studio.sheet.sticker_max_width_mm && studio.sheet.sticker_max_height_mm
              ? " (fitted inside both)"
              : ""}.</span
          >
          <span class="row">
            <button
              class="small"
              disabled={!studio.sheet.placements.length}
              onclick={() => studio.applySheetSize(studio.selection.length > 0)}
              >Apply to {studio.selection.length ? "selected" : "all"}</button
            >
            <button
              class="ghost small"
              onclick={() => studio.mutate((s) => ((s.sticker_max_width_mm = null), (s.sticker_max_height_mm = null)))}
              >Clear</button
            >
          </span>
        </div>
      {/if}
      <label
        >Sheet colour
        <span class="row">
          <input
            type="color"
            value={studio.sheet.background || "#ffffff"}
            onchange={(e) => {
              const v = e.currentTarget.value;
              studio.mutate((s) => (s.background = v === "#ffffff" ? null : v));
            }}
          />
          {#if studio.sheet.background}<button class="ghost small" onclick={() => studio.mutate((s) => (s.background = null))}>white</button>{/if}
        </span>
      </label>
    </div>
  </section>

  <section>
    <h3>Arrange</h3>
    <label class="inline">
      Rotation
      <select bind:value={rotations}>
        <option value="none">Keep rotation</option>
        <option value="90">90° steps</option>
        <option value="free">Free (15° steps, slower)</option>
      </select>
    </label>
    <div class="col">
      <button
        class="primary"
        disabled={!studio.sheet.placements.length || !!studio.busy}
        onclick={() => studio.autoArrange(rotations, "arrange", sel.length > 0)}
        title="Pack the stickers as densely as possible. Locked stickers stay where they are."
      >
        ✨ Auto-arrange {sel.length ? "selected" : "all"}
      </button>
      <button
        disabled={!studio.sheet.placements.length || !!studio.busy}
        onclick={() => studio.autoArrange(rotations, "fill", sel.length > 0)}
        title="Add copies into the remaining free space"
      >
        Fill sheet with copies of {sel.length ? "selected" : "all"}
      </button>
      <button class="ghost small" disabled={!studio.sheet.placements.length} onclick={clearSheet}>Clear sheet</button>
    </div>
  </section>

  <section>
    <h3>
      Check
      <span class="count">{studio.sheet.placements.length} sticker{studio.sheet.placements.length === 1 ? "" : "s"}</span>
    </h3>
    {#if !studio.sheet.placements.length}
      <p class="muted">Nothing on the sheet yet.</p>
    {:else if !studio.issues.length}
      <p class="ok">✓ Ready to print</p>
    {/if}
    {#each [...errors, ...warnings] as i (i.code)}
      <button class="issue {i.level}" onclick={() => selectIssue(i.placements)}>
        <span>{i.level === "error" ? "⛔" : "⚠"}</span>
        <span>{i.message}{i.placements.length ? ` (${i.placements.length})` : ""}</span>
      </button>
    {/each}
  </section>

  <section class="print">
    <button disabled={!studio.sheet.placements.length} onclick={() => (studio.dialog = "preview")}>👁 Preview print</button>
    <button
      class="primary big"
      disabled={!studio.sheet.placements.length || errors.length > 0 || !!studio.busy}
      onclick={() => (studio.dialog = "submit")}
      title={errors.length ? "Fix the problems above first" : ""}
    >
      🖨 Send to printer…
    </button>
  </section>
</aside>

<style>
  .size-pair {
    display: flex;
    align-items: center;
    gap: 4px;
    color: var(--muted);
  }
  .size-pair input {
    width: 64px;
  }
  .size-hint {
    display: flex;
    flex-direction: column;
    gap: 6px;
    font-size: 12.5px;
  }
  .inspector {
    width: 300px;
    border-left: 1px solid var(--border);
    overflow-y: auto;
    display: flex;
    flex-direction: column;
  }
  section {
    padding: 12px 14px;
    border-bottom: 1px solid var(--border);
    display: flex;
    flex-direction: column;
    gap: 8px;
  }
  h3 {
    margin: 0;
    font-size: 13px;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    color: var(--muted);
    display: flex;
    justify-content: space-between;
  }
  .count {
    text-transform: none;
    letter-spacing: 0;
  }
  .asset-head {
    display: flex;
    gap: 10px;
    align-items: center;
  }
  .asset-head img {
    width: 52px;
    height: 52px;
    object-fit: contain;
    background: var(--checker);
    border-radius: 6px;
    border: 1px solid var(--border);
  }
  .name {
    font-weight: 600;
    word-break: break-word;
  }
  .fields {
    display: flex;
    flex-direction: column;
    gap: 6px;
  }
  .fields label,
  label.inline {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 8px;
    font-size: 13px;
  }
  .fields select {
    max-width: 170px;
  }
  .unit-input {
    display: flex;
    align-items: center;
    gap: 4px;
    color: var(--muted);
    font-size: 12px;
  }
  .unit-input input {
    width: 76px;
  }
  .col {
    display: flex;
    flex-direction: column;
    gap: 6px;
  }
  .ok {
    color: var(--ok);
    margin: 0;
    font-weight: 600;
  }
  .issue {
    display: flex;
    gap: 8px;
    text-align: left;
    background: none;
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 6px 8px;
    font-size: 12.5px;
  }
  .issue.error {
    border-color: #fecaca;
    background: #fef2f2;
    color: #991b1b;
  }
  .issue.warning {
    border-color: #fde68a;
    background: #fffbeb;
    color: #92400e;
  }
  .print {
    margin-top: auto;
    border-bottom: none;
  }
  .big {
    padding: 12px;
    font-size: 16px;
  }
</style>
