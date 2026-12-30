<script lang="ts">
  import { serverText, t } from "../lib/i18n.svelte";
  import { studio } from "../lib/state.svelte";
  import { api, thumbUrl } from "../lib/api";
  import type { Placement } from "../lib/types";

  let svg: SVGSVGElement | undefined = $state();
  let wrap: HTMLDivElement | undefined = $state();
  let zoom = $state(1);
  let center = $state<{ x: number; y: number } | null>(null);
  let wrapSize = $state({ w: 800, h: 600 });
  let marquee = $state<{ x0: number; y0: number; x1: number; y1: number } | null>(null);
  let dropHint = $state(false);

  const media = $derived(studio.media);
  const W = $derived(media?.width_mm ?? 101.6);
  const H = $derived(media?.height_mm ?? 177.8);
  const edge = $derived(studio.info?.edge_margin_mm ?? 2.5);
  const PAD = 12;

  // stickers parked below the sheet (did not fit) extend the drawing
  const contentBottom = $derived(
    Math.max(H, ...studio.sheet.placements.map((p) => p.y + (p.width * aspect(p)) / 2 + 4)),
  );

  const view = $derived.by(() => {
    const baseW = W + PAD * 2;
    const baseH = contentBottom + PAD * 2;
    const ratio = wrapSize.w / Math.max(1, wrapSize.h);
    let vw = baseW;
    let vh = baseH;
    if (vw / vh < ratio) vw = vh * ratio;
    else vh = vw / ratio;
    vw /= zoom;
    vh /= zoom;
    const c = center ?? { x: W / 2, y: baseH / 2 - PAD };
    return { x: c.x - vw / 2, y: c.y - vh / 2, w: vw, h: vh };
  });
  const pxPerMm = $derived(wrapSize.w / view.w);
  const handleR = $derived(7 / pxPerMm);

  $effect(() => {
    if (!wrap) return;
    const ro = new ResizeObserver(() => {
      if (wrap) wrapSize = { w: wrap.clientWidth, h: wrap.clientHeight };
    });
    ro.observe(wrap);
    return () => ro.disconnect();
  });

  function aspect(p: Placement): number {
    return studio.assetsById.get(p.asset_id)?.aspect ?? 1;
  }

  function toMm(ev: { clientX: number; clientY: number }): { x: number; y: number } {
    const m = svg!.getScreenCTM()!.inverse();
    const pt = new DOMPoint(ev.clientX, ev.clientY).matrixTransform(m);
    return { x: pt.x, y: pt.y };
  }

  export function fit() {
    zoom = 1;
    center = null;
  }

  function onWheel(ev: WheelEvent) {
    ev.preventDefault();
    const before = toMm(ev);
    const factor = Math.exp(-ev.deltaY * 0.0015);
    const nz = Math.min(8, Math.max(0.5, zoom * factor));
    const c = center ?? { x: view.x + view.w / 2, y: view.y + view.h / 2 };
    // keep the point under the cursor fixed
    const k = zoom / nz;
    center = { x: before.x + (c.x - before.x) * k, y: before.y + (c.y - before.y) * k };
    zoom = nz;
  }

  // ------------------------------------------------------------------ dragging
  type Drag =
    | { kind: "move"; start: { x: number; y: number }; orig: Map<string, { x: number; y: number }>; key: string; moved: boolean }
    | { kind: "rotate"; id: string; key: string }
    | { kind: "scale"; id: string; key: string; startDist: number; origWidth: number }
    | { kind: "pan"; startClient: { x: number; y: number }; origCenter: { x: number; y: number } }
    | { kind: "marquee"; additive: boolean };
  let drag: Drag | null = null;

  function capture(ev: PointerEvent) {
    svg?.setPointerCapture(ev.pointerId);
  }

  function onPlacementDown(ev: PointerEvent, p: Placement) {
    if (ev.button !== 0) return;
    ev.stopPropagation();
    if (ev.shiftKey || ev.ctrlKey || ev.metaKey) {
      studio.selection = studio.selection.includes(p.id)
        ? studio.selection.filter((id) => id !== p.id)
        : [...studio.selection, p.id];
      return;
    }
    if (!studio.selection.includes(p.id)) studio.selection = [p.id];
    const orig = new Map<string, { x: number; y: number }>();
    for (const q of studio.selected) if (!q.locked) orig.set(q.id, { x: q.x, y: q.y });
    if (!orig.size) return;
    drag = { kind: "move", start: toMm(ev), orig, key: `move-${Date.now()}`, moved: false };
    capture(ev);
  }

  function onRotateDown(ev: PointerEvent, p: Placement) {
    ev.stopPropagation();
    drag = { kind: "rotate", id: p.id, key: `rot-${Date.now()}` };
    capture(ev);
  }

  function onScaleDown(ev: PointerEvent, p: Placement) {
    ev.stopPropagation();
    const m = toMm(ev);
    drag = { kind: "scale", id: p.id, key: `scale-${Date.now()}`, startDist: Math.hypot(m.x - p.x, m.y - p.y), origWidth: p.width };
    capture(ev);
  }

  function onBackgroundDown(ev: PointerEvent) {
    if (ev.button === 1 || (ev.button === 0 && ev.altKey)) {
      drag = { kind: "pan", startClient: { x: ev.clientX, y: ev.clientY }, origCenter: { x: view.x + view.w / 2, y: view.y + view.h / 2 } };
      capture(ev);
      ev.preventDefault();
      return;
    }
    if (ev.button !== 0) return;
    const m = toMm(ev);
    marquee = { x0: m.x, y0: m.y, x1: m.x, y1: m.y };
    drag = { kind: "marquee", additive: ev.shiftKey || ev.ctrlKey };
    if (!ev.shiftKey && !ev.ctrlKey) studio.selection = [];
    capture(ev);
  }

  function onMove(ev: PointerEvent) {
    if (!drag) return;
    if (drag.kind === "pan") {
      const dx = (ev.clientX - drag.startClient.x) / pxPerMm;
      const dy = (ev.clientY - drag.startClient.y) / pxPerMm;
      center = { x: drag.origCenter.x - dx, y: drag.origCenter.y - dy };
      return;
    }
    const m = toMm(ev);
    if (drag.kind === "marquee" && marquee) {
      marquee = { ...marquee, x1: m.x, y1: m.y };
      return;
    }
    if (drag.kind === "move") {
      const d = drag;
      let dx = m.x - d.start.x;
      let dy = m.y - d.start.y;
      if (!d.moved && Math.hypot(dx, dy) * pxPerMm < 3) return;
      d.moved = true;
      if (!ev.altKey) {
        dx = Math.round(dx * 2) / 2;
        dy = Math.round(dy * 2) / 2;
      }
      studio.mutate((s) => {
        for (const p of s.placements) {
          const o = d.orig.get(p.id);
          if (o) {
            p.x = +(o.x + dx).toFixed(2);
            p.y = +(o.y + dy).toFixed(2);
          }
        }
      }, d.key);
      return;
    }
    const p = studio.sheet.placements.find((q) => q.id === (drag as any).id);
    if (!p) return;
    if (drag.kind === "rotate") {
      let a = (Math.atan2(m.y - p.y, m.x - p.x) * 180) / Math.PI + 90;
      if (!ev.shiftKey) a = Math.round(a / 15) * 15;
      a = ((a % 360) + 360) % 360;
      studio.mutate((s) => {
        const t = s.placements.find((q) => q.id === p.id);
        if (t) t.rotation = +a.toFixed(1);
      }, drag.key);
    } else if (drag.kind === "scale") {
      const dist = Math.hypot(m.x - p.x, m.y - p.y);
      let w = (drag.origWidth * dist) / Math.max(0.1, drag.startDist);
      w = Math.max(5, Math.min(400, ev.altKey ? w : Math.round(w * 2) / 2));
      studio.mutate((s) => {
        const t = s.placements.find((q) => q.id === p.id);
        if (t) t.width = +w.toFixed(1);
      }, drag.key);
    }
  }

  function onUp() {
    if (drag?.kind === "marquee" && marquee) {
      const x0 = Math.min(marquee.x0, marquee.x1), x1 = Math.max(marquee.x0, marquee.x1);
      const y0 = Math.min(marquee.y0, marquee.y1), y1 = Math.max(marquee.y0, marquee.y1);
      if (x1 - x0 > 1 || y1 - y0 > 1) {
        const hits = studio.sheet.placements.filter((p) => p.x >= x0 && p.x <= x1 && p.y >= y0 && p.y <= y1).map((p) => p.id);
        studio.selection = drag.additive ? [...new Set([...studio.selection, ...hits])] : hits;
      }
    }
    marquee = null;
    drag = null;
    studio.endCoalesce();
  }

  // ------------------------------------------------------------------ drop
  function onDragOver(ev: DragEvent) {
    if (ev.dataTransfer?.types.includes("application/x-pixcut-studio-asset") || ev.dataTransfer?.types.includes("Files")) {
      ev.preventDefault();
      dropHint = true;
    }
  }

  async function onDrop(ev: DragEvent) {
    ev.preventDefault();
    dropHint = false;
    const at = toMm(ev);
    const id = ev.dataTransfer?.getData("application/x-pixcut-studio-asset");
    if (id) {
      const a = studio.assetsById.get(id);
      if (a) studio.addAsset(a, at);
      return;
    }
    const files = [...(ev.dataTransfer?.files ?? [])];
    if (!files.length) return;
    studio.busy = t("Uploading…");
    try {
      const res = await api.upload(files, studio.folder ?? "", studio.user);
      await studio.loadLibrary();
      for (const r of res) {
        if (r.ok && r.asset) studio.addAsset(r.asset, at);
        else studio.toast(`${r.file}: ${serverText(r.error)}`, "error");
      }
    } catch (e) {
      studio.error(e);
    } finally {
      studio.busy = null;
    }
  }

  // ------------------------------------------------------------------ keyboard
  function onKey(ev: KeyboardEvent) {
    if (studio.view !== "editor") return;
    const t = ev.target as HTMLElement;
    if (t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.tagName === "SELECT" || t.isContentEditable)) return;
    if (document.querySelector(".modal-backdrop")) return;
    const mod = ev.ctrlKey || ev.metaKey;
    if (mod && ev.key.toLowerCase() === "z") {
      ev.preventDefault();
      ev.shiftKey ? studio.redo() : studio.undo();
    } else if (mod && ev.key.toLowerCase() === "y") {
      ev.preventDefault();
      studio.redo();
    } else if (mod && ev.key.toLowerCase() === "d") {
      ev.preventDefault();
      studio.duplicateSelected();
    } else if (mod && ev.key.toLowerCase() === "a") {
      ev.preventDefault();
      studio.selection = studio.sheet.placements.map((p) => p.id);
    } else if (ev.key === "Delete" || ev.key === "Backspace") {
      ev.preventDefault();
      studio.removeSelected();
    } else if (ev.key === "Escape") {
      studio.selection = [];
    } else if (ev.key.toLowerCase() === "r" && !mod) {
      studio.updateSelected((p) => (p.rotation = (((p.rotation + (ev.shiftKey ? -90 : 90)) % 360) + 360) % 360));
    } else if (ev.key.startsWith("Arrow") && studio.selection.length) {
      ev.preventDefault();
      const step = ev.shiftKey ? 5 : 0.5;
      const dx = ev.key === "ArrowLeft" ? -step : ev.key === "ArrowRight" ? step : 0;
      const dy = ev.key === "ArrowUp" ? -step : ev.key === "ArrowDown" ? step : 0;
      studio.updateSelected((p) => {
        if (!p.locked) {
          p.x = +(p.x + dx).toFixed(2);
          p.y = +(p.y + dy).toFixed(2);
        }
      }, "nudge");
    }
  }

  function cutClass(p: Placement): string {
    const lvl = studio.issueIndex.get(p.id);
    return lvl === "error" ? "cut bad" : lvl === "warning" ? "cut warn" : "cut";
  }
</script>

<svelte:window onkeydown={onKey} onkeyup={() => studio.endCoalesce()} />

<div
  class="canvas-wrap"
  class:drop={dropHint}
  bind:this={wrap}
  ondragover={onDragOver}
  ondragleave={() => (dropHint = false)}
  ondrop={onDrop}
  role="application"
  aria-label={t("Sticker sheet")}
>
  <svg
    bind:this={svg}
    viewBox="{view.x} {view.y} {view.w} {view.h}"
    onwheel={onWheel}
    onpointerdown={onBackgroundDown}
    onpointermove={onMove}
    onpointerup={onUp}
    onpointercancel={onUp}
    role="presentation"
  >
    <defs>
      <pattern id="grid" width="10" height="10" patternUnits="userSpaceOnUse">
        <path d="M 10 0 L 0 0 0 10" fill="none" stroke="#e5e7eb" stroke-width="0.15" />
      </pattern>
      <filter id="shadow" x="-5%" y="-5%" width="110%" height="110%">
        <feDropShadow dx="0" dy="0.6" stdDeviation="1.2" flood-opacity="0.25" />
      </filter>
    </defs>

    <rect x="0" y="0" width={W} height={H} fill={studio.sheet.background || "#fff"} filter="url(#shadow)" />
    <rect x="0" y="0" width={W} height={H} fill="url(#grid)" />
    {#if media?.can_cut}
      <rect class="safe" x={edge} y={edge} width={W - 2 * edge} height={H - 2 * edge} />
    {/if}
    {#if contentBottom > H + 1}
      <text x={W / 2} y={H + 7} class="parked-label" text-anchor="middle">{t("Not on the sheet: these stickers will not be printed")}</text>
    {/if}

    {#each studio.sheet.placements as p (p.id)}
      {@const a = studio.assetsById.get(p.asset_id)}
      {@const h = p.width * (a?.aspect ?? 1)}
      {@const cut = media?.can_cut ? studio.cutFor(p) : null}
      {@const sel = studio.selection.includes(p.id)}
      <g
        class="placement"
        class:selected={sel}
        class:locked={p.locked}
        transform="translate({p.x} {p.y}) rotate({p.rotation}) scale({p.flip ? -1 : 1} 1)"
        onpointerdown={(e) => onPlacementDown(e, p)}
        role="button"
        tabindex="-1"
        aria-label={a?.name ?? t("missing image")}
      >
        {#if a}
          <image href={thumbUrl(a, true)} x={-p.width / 2} y={-h / 2} width={p.width} height={h} preserveAspectRatio="none" />
        {:else}
          <rect x={-p.width / 2} y={-h / 2} width={p.width} height={h} class="missing" />
        {/if}
        {#if cut}
          <path
            class={cutClass(p)}
            d={cut.path}
            transform="translate({-p.width / 2} {-h / 2}) scale({cut.scale})"
          />
        {/if}
        <rect class="hit" x={-p.width / 2} y={-h / 2} width={p.width} height={h} />
        {#if sel}
          <rect class="sel-box" x={-p.width / 2} y={-h / 2} width={p.width} height={h} />
        {/if}
      </g>
    {/each}

    {#if studio.selection.length === 1}
      {@const p = studio.selected[0]}
      {#if p && !p.locked}
        {@const h = p.width * aspect(p)}
        <g transform="translate({p.x} {p.y}) rotate({p.rotation})">
          <line x1="0" y1={-h / 2} x2="0" y2={-h / 2 - 22 / pxPerMm} class="handle-line" />
          <circle
            class="handle rotate"
            cx="0"
            cy={-h / 2 - 22 / pxPerMm}
            r={handleR}
            onpointerdown={(e) => onRotateDown(e, p)}
            role="slider"
            aria-label={t("Rotate")}
            aria-valuenow={p.rotation}
            tabindex="-1"
          />
          <rect
            class="handle scale"
            x={p.width / 2 - handleR}
            y={h / 2 - handleR}
            width={handleR * 2}
            height={handleR * 2}
            onpointerdown={(e) => onScaleDown(e, p)}
            role="slider"
            aria-label={t("Resize")}
            aria-valuenow={p.width}
            tabindex="-1"
          />
        </g>
      {/if}
    {/if}

    {#if marquee}
      <rect
        class="marquee"
        x={Math.min(marquee.x0, marquee.x1)}
        y={Math.min(marquee.y0, marquee.y1)}
        width={Math.abs(marquee.x1 - marquee.x0)}
        height={Math.abs(marquee.y1 - marquee.y0)}
      />
    {/if}
  </svg>

  <div class="zoom-bar">
    <button class="icon" title={t("Zoom out")} onclick={() => (zoom = Math.max(0.5, zoom / 1.25))}>−</button>
    <button class="ghost small" title={t("Fit sheet")} onclick={fit}>{Math.round(zoom * 100)}%</button>
    <button class="icon" title={t("Zoom in")} onclick={() => (zoom = Math.min(8, zoom * 1.25))}>+</button>
  </div>
  {#if !studio.sheet.placements.length}
    <div class="empty-hint">
      <p><strong>{t("Add stickers")}</strong> {t("from the library on the left,")}<br />{t("or drop image files here.")}</p>
    </div>
  {/if}
</div>

<style>
  svg :global(g:focus),
  svg :global(circle:focus),
  svg :global(rect:focus) {
    outline: none;
  }
  .canvas-wrap {
    position: relative;
    flex: 1;
    min-height: 0;
    background: var(--canvas-bg);
    overflow: hidden;
  }
  .canvas-wrap.drop {
    outline: 3px dashed var(--accent);
    outline-offset: -6px;
  }
  svg {
    width: 100%;
    height: 100%;
    display: block;
    touch-action: none;
    user-select: none;
  }
  .safe {
    fill: none;
    stroke: #94a3b8;
    stroke-width: 0.25;
    stroke-dasharray: 1.5 1.5;
  }
  .parked-label {
    font-size: 3.2px;
    fill: #b45309;
  }
  .placement {
    cursor: move;
  }
  .placement.locked {
    cursor: default;
  }
  .hit {
    fill: transparent;
  }
  .missing {
    fill: #fee2e2;
    stroke: #dc2626;
    stroke-width: 0.4;
  }
  .cut {
    fill: none;
    stroke: #e11d48;
    stroke-width: 1.6px;
    vector-effect: non-scaling-stroke;
    pointer-events: none;
  }
  .cut.warn {
    stroke: #f59e0b;
    stroke-dasharray: 4 2;
  }
  .cut.bad {
    stroke: #dc2626;
    stroke-dasharray: 2 2;
  }
  .sel-box {
    fill: none;
    stroke: var(--accent);
    stroke-width: 1.5px;
    stroke-dasharray: 3 2;
    vector-effect: non-scaling-stroke;
    pointer-events: none;
  }
  .handle {
    fill: #fff;
    stroke: var(--accent);
    stroke-width: 1.5px;
    vector-effect: non-scaling-stroke;
  }
  .handle.rotate {
    cursor: grab;
  }
  .handle.scale {
    cursor: nwse-resize;
  }
  .handle-line {
    stroke: var(--accent);
    stroke-width: 1.2px;
    vector-effect: non-scaling-stroke;
  }
  .marquee {
    fill: rgba(59, 130, 246, 0.08);
    stroke: var(--accent);
    stroke-width: 1px;
    vector-effect: non-scaling-stroke;
  }
  .zoom-bar {
    position: absolute;
    right: 12px;
    bottom: 12px;
    display: flex;
    gap: 4px;
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 4px;
  }
  .empty-hint {
    position: absolute;
    inset: 0;
    display: grid;
    place-items: center;
    pointer-events: none;
    color: var(--muted);
    text-align: center;
  }
  .empty-hint p {
    background: color-mix(in srgb, var(--panel) 85%, transparent);
    padding: 12px 18px;
    border-radius: 10px;
  }
</style>
