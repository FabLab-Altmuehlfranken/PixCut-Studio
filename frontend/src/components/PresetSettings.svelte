<script lang="ts">
  // Staff page: the knife pressure presets the printers can use. Changes save at once.
  import { api } from "../lib/api";
  import { serverText, t } from "../lib/i18n.svelte";
  import { studio } from "../lib/state.svelte";
  import type { CutPreset, CutPresets } from "../lib/types";

  let { cut = $bindable() }: { cut: CutPresets } = $props();

  const max = $derived(Math.min(60, cut.kp_max));
  let name = $state("");
  let kp = $state(42);
  let perfKp = $state(53);

  async function run(change: () => Promise<CutPresets>): Promise<boolean> {
    try {
      cut = await change();
      studio.toast(t("Settings saved."), "ok");
      return true;
    } catch (e) {
      studio.error(e);
      return false;
    }
  }

  const clamp = (n: number, old: number) => (Number.isFinite(n) ? Math.min(max, Math.max(1, Math.round(n))) : old);

  async function change(p: CutPreset, key: "name" | "kp" | "perf_kp", input: HTMLInputElement) {
    const value = key === "name" ? input.value.trim() : clamp(input.valueAsNumber, p[key]);
    input.value = String(value);
    if (value === p[key]) return;
    const next = { name: p.name, kp: p.kp, perf_kp: p.perf_kp, [key]: value };
    if (!(await run(() => api.changePreset(p.id, next)))) input.value = String(p[key]);
  }

  async function add() {
    if (await run(() => api.addPreset({ name: name.trim(), kp: clamp(kp, 42), perf_kp: clamp(perfKp, 53) }))) name = "";
  }

  function remove(p: CutPreset) {
    if (!p.default && !confirm(t("Delete the preset “{name}”?", { name: p.name }))) return;
    void run(() => api.removePreset(p.id));
  }
</script>

<fieldset>
  <legend>{t("Knife pressure presets")}</legend>
  <p class="muted small">
    {t("One preset per material. A change applies to every printer that uses the preset, from its next job on. Test a new pressure on a spare sheet: too much cuts through the backing and wears the cutting strip.")}
  </p>
  <table>
    <thead>
      <tr><th>{t("Name")}</th><th>{t("Kiss cut")}</th><th>{t("Perforation")}</th><th></th></tr>
    </thead>
    <tbody>
      {#each cut.presets as p (p.id)}
        <tr>
          <td>
            {#if p.default}{serverText(p.name)}
            {:else}<input value={p.name} maxlength="40" aria-label={t("Name")} onchange={(e) => change(p, "name", e.currentTarget)} />{/if}
          </td>
          <td><input type="number" min="1" {max} value={p.kp} aria-label={t("Kiss cut")} onchange={(e) => change(p, "kp", e.currentTarget)} /></td>
          <td><input type="number" min="1" {max} value={p.perf_kp} aria-label={t("Perforation")} onchange={(e) => change(p, "perf_kp", e.currentTarget)} /></td>
          <td>
            {#if !p.default}<button class="small" onclick={() => remove(p)}>{t("Delete")}</button>
            {:else if p.changed}<button class="small" onclick={() => remove(p)}>{t("Reset to {kp} / {perf}", { kp: p.default.kp, perf: p.default.perf_kp })}</button>{/if}
          </td>
        </tr>
      {/each}
      <tr>
        <td><input bind:value={name} maxlength="40" placeholder={t("New preset, e.g. the material")} aria-label={t("Name")} /></td>
        <td><input type="number" min="1" {max} bind:value={kp} aria-label={t("Kiss cut")} /></td>
        <td><input type="number" min="1" {max} bind:value={perfKp} aria-label={t("Perforation")} /></td>
        <td><button class="small primary" disabled={!name.trim()} onclick={add}>{t("Add")}</button></td>
      </tr>
    </tbody>
  </table>
  <p class="muted small">{t("The perforation pressure is only used while perforation is switched on in the settings.")}</p>
</fieldset>

<style>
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
  th {
    text-align: left;
    font-weight: 500;
    font-size: 12.5px;
  }
  td {
    padding: 3px 8px 3px 0;
  }
  td:first-child {
    width: 50%;
  }
  td:first-child input {
    width: 100%;
  }
  input[type="number"] {
    width: 80px;
  }
  p {
    margin: 0;
  }
  .small {
    font-size: 12.5px;
  }
</style>
