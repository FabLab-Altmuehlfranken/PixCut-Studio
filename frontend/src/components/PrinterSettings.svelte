<script lang="ts">
  // Staff page: name, paper, priority and on/off of every printer. Changes save at once.
  import { api } from "../lib/api";
  import { mediaLabel, serverText, t } from "../lib/i18n.svelte";
  import { printers } from "../lib/printers.svelte";
  import { studio } from "../lib/state.svelte";
  import type { CutPresets, Printer, PrinterPatch } from "../lib/types";
  import PresetSettings from "./PresetSettings.svelte";

  const media = $derived(studio.info?.media ?? []);
  let cut = $state<CutPresets | null>(null);
  $effect(() => {
    api.presets().then((r) => (cut = r), (e) => studio.error(e));
  });
  const cuts = (p: Printer) => media.find((m) => m.key === p.paper)?.can_cut ?? true;

  async function save(p: Printer, patch: PrinterPatch, input: HTMLInputElement | HTMLSelectElement) {
    try {
      await api.updatePrinter(p.id, patch);
      studio.toast(t("Settings saved."), "ok");
    } catch (e) {
      studio.error(e);
      // put the old value back
      if (input instanceof HTMLInputElement && input.type === "checkbox") input.checked = p.enabled;
      else if (patch.preset) input.value = p.preset ?? "";
      else if (patch.material) input.value = p.material ?? "auto";
      else input.value = patch.name !== undefined ? p.name : String(p.priority);
    }
    await printers.load();
  }

  function setPriority(p: Printer, input: HTMLInputElement) {
    const n = Math.min(99, Math.max(0, Math.round(input.valueAsNumber)));
    input.value = String(Number.isNaN(n) ? p.priority : n);
    if (!Number.isNaN(n) && n !== p.priority) void save(p, { priority: n }, input);
  }

  async function forget(p: Printer) {
    if (!confirm(t("Remove “{name}” and its settings?", { name: p.name }))) return;
    try {
      await api.forgetPrinter(p.id);
      await printers.load();
    } catch (e) {
      studio.error(e);
    }
  }
</script>

<div class="settings">
  <p class="muted small">
    {t("Printers share the queue. A job goes to the ready printer with the right paper and material and the highest priority. If that one is busy, the next one takes it; printers with the same priority take turns.")}
  </p>
  {#each printers.list as p (p.id)}
    <fieldset>
      <legend>{p.name}</legend>
      <div class="muted small">
        {serverText(p.label)}{#if p.detail || p.alerts}: {serverText(p.detail || p.alerts)}{/if}
        · {p.serial ? t("Serial number {serial}", { serial: p.serial }) : t("USB port {port}", { port: p.port ?? "" })}
      </div>
      <label>{t("Name")} <input maxlength="40" value={p.name} onchange={(e) => save(p, { name: e.currentTarget.value }, e.currentTarget)} /></label>
      <label>{t("Loaded paper")}
        <select value={p.material} onchange={(e) => save(p, { material: e.currentTarget.value }, e.currentTarget)}>
          <option value="auto">{t("detect automatically")}</option>
          {#each media as m (m.key)}<option value={m.key}>{serverText(m.label)}</option>{/each}
          <option value="any">{t("any: send every job here")}</option>
        </select>
      </label>
      {#if p.material === "auto" && p.connected}
        {#if p.detected}
          <p class="muted small">{t("Detected: {paper}", { paper: mediaLabel(media, p.detected) })}</p>
        {:else if p.state !== "busy"}
          <p class="small {printers.list.length > 1 ? 'warn' : 'muted'}">{t("This printer does not say which paper is loaded, so it gets jobs for every paper size. Choose the paper here, and change it when you load another one.")}</p>
        {/if}
      {/if}
      {#if cut && cuts(p)}
        <label>{t("Loaded material")}
          <select value={p.preset} onchange={(e) => save(p, { preset: e.currentTarget.value }, e.currentTarget)}>
            {#each cut.presets as c (c.id)}<option value={c.id}>{serverText(c.name)} ({c.kp})</option>{/each}
          </select>
        </label>
      {/if}
      <label>{t("Priority (higher prints first)")}
        <input type="number" min="0" max="99" value={p.priority} onchange={(e) => setPriority(p, e.currentTarget)} />
      </label>
      <label class="check">
        <input type="checkbox" checked={p.enabled} onchange={(e) => save(p, { enabled: e.currentTarget.checked }, e.currentTarget)} />
        {t("Takes jobs from the queue")}
      </label>
      {#if !p.connected}
        <div><button class="small" onclick={() => forget(p)}>{t("Remove printer")}</button></div>
      {/if}
    </fieldset>
  {:else}
    <p class="muted">{t("No printer connected")}{#if printers.error}: {serverText(printers.error)}{/if}</p>
  {/each}
  {#if cut}<PresetSettings bind:cut />{/if}
</div>

<style>
  .settings {
    display: flex;
    flex-direction: column;
    gap: 14px;
    max-width: 700px;
  }
  fieldset {
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 10px 14px 14px;
    display: flex;
    flex-direction: column;
    gap: 8px;
    background: var(--panel);
  }
  legend {
    font-weight: 600;
  }
  label {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 12px;
  }
  label.check {
    justify-content: flex-start;
  }
  input[type="number"] {
    width: 90px;
  }
  select {
    max-width: 60%;
  }
  p {
    margin: 0;
  }
  .small {
    font-size: 12.5px;
  }
  .warn {
    color: #b45309;
  }
</style>
