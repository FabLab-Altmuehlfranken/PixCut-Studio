<script lang="ts">
  import { mediaLabel, serverText, t } from "../lib/i18n.svelte";
  import { printers } from "../lib/printers.svelte";
  import { studio } from "../lib/state.svelte";

  $effect(() => printers.poll());

  const canCut = (paper: string | null) => studio.info?.media.find((m) => m.key === paper)?.can_cut ?? true;
  const material = (id: string) => studio.info?.materials.find((m) => m.id === id)?.name;
  const several = $derived(printers.list.length > 1);
</script>

<div class="printers">
  {#if !printers.loaded}
    <div class="printer-card"><div class="dot"></div><div class="pname">…</div></div>
  {:else}
    {#each printers.list as p (p.id)}
      <div class="printer-card {p.state}" class:paused={!p.enabled}>
        <div class="dot"></div>
        <div>
          <div class="pname">{several ? p.name : t("Printer")}: {serverText(p.label)}</div>
          <div class="muted small">{serverText(p.detail || p.alerts || p.sub_state)}</div>
          {#if !p.enabled}<div class="small off">{t("Paused by staff")}</div>{/if}
          {#if canCut(p.paper) && material(p.preset)}<div class="muted small">{serverText(material(p.preset))}</div>{/if}
          {#if p.paper}<div class="muted small">{mediaLabel(studio.info?.media, p.paper)}</div>{/if}
        </div>
      </div>
    {:else}
      <div class="printer-card disconnected">
        <div class="dot"></div>
        <div>
          <div class="pname">{t("No printer connected")}</div>
          <div class="muted small">{serverText(printers.error)}</div>
        </div>
      </div>
    {/each}
  {/if}
</div>

<style>
  .printers {
    display: flex;
    flex-wrap: wrap;
    gap: 10px;
  }
  .printer-card {
    display: flex;
    gap: 12px;
    align-items: center;
    padding: 10px 16px;
    border-radius: 10px;
    background: var(--panel);
    border: 1px solid var(--border);
    min-width: 240px;
    max-width: 420px;
  }
  .paused {
    opacity: 0.7;
  }
  .dot {
    width: 13px;
    height: 13px;
    flex: none;
    border-radius: 50%;
    background: #94a3b8;
  }
  .ready .dot {
    background: #16a34a;
  }
  .busy .dot {
    background: #3b82f6;
    animation: pulse 1.2s infinite;
  }
  .error .dot,
  .disconnected .dot {
    background: #dc2626;
  }
  .paused .dot {
    background: #94a3b8;
    animation: none;
  }
  @keyframes pulse {
    50% {
      opacity: 0.4;
    }
  }
  .pname {
    font-weight: 600;
  }
  .small {
    font-size: 12.5px;
  }
  .off {
    color: #b45309;
  }
</style>
