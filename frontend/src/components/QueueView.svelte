<script lang="ts">
  import { api } from "../lib/api";
  import { clock, serverText, t, tn } from "../lib/i18n.svelte";
  import { studio } from "../lib/state.svelte";
  import type { Job, PrinterStatus } from "../lib/types";
  import { jobMessage, STATUS_LABEL } from "../lib/jobs";

  let printer = $state<PrinterStatus | null>(null);
  const active = $derived(studio.jobs.filter((j) => ["pending", "queued", "printing"].includes(j.status)).reverse());
  const recent = $derived(studio.jobs.filter((j) => !["pending", "queued", "printing"].includes(j.status)).slice(0, 30));

  $effect(() => {
    let stop = false;
    const tick = async () => {
      try {
        printer = await api.printer();
      } catch {
        printer = null;
      }
      if (!stop) setTimeout(tick, 5000);
    };
    void tick();
    return () => (stop = true);
  });

  async function cancel(j: Job) {
    if (!confirm(t("Cancel “{name}”?", { name: j.name }))) return;
    try {
      await api.cancelJob(j.id);
      await studio.loadJobs();
    } catch (e) {
      studio.error(e);
    }
  }

  function when(seconds: number | null): string {
    return seconds ? clock(seconds) : "";
  }
</script>

<div class="page">
  <div class="printer-card {printer?.state ?? 'unknown'}">
    <div class="dot"></div>
    <div>
      <div class="pname">{t("Printer: {status}", { status: printer ? serverText(printer.label) : "…" })}</div>
      <div class="muted small">{serverText(printer?.detail ?? printer?.alerts ?? printer?.sub_state)}</div>
    </div>
  </div>

  <h2>{t("In the queue")}</h2>
  {#if !active.length}
    <p class="muted">{t("Nothing waiting. Sheets you send to the printer appear here.")}</p>
  {/if}
  <div class="cards">
    {#each active as j (j.id)}
      <div class="job {j.status}" class:mine={j.mine}>
        {#if j.details}
          <img src="/api/jobs/{j.id}/preview.png" alt="" loading="lazy" />
        {:else}
          <div class="noprev" title={t("Someone else's sheet")}>🔒</div>
        {/if}
        <div class="info">
          <div class="title">{j.details ? j.name : t("Someone else's sheet")}{#if j.mine}<span class="you"> · {t("yours")}</span>{/if}</div>
          <div class="muted small">{#if j.details}{j.owner || t("anonymous")} · {/if}{tn(j.count, "{n} sticker", "{n} stickers")} · {when(j.created_at)}</div>
          {#if j.note}<div class="note small">“{j.note}”</div>{/if}
          <div class="status">
            <span class="badge {j.status}">{t(STATUS_LABEL[j.status])}</span>
            {#if j.position}<span class="muted small">{t("#{n} in line", { n: j.position })}</span>{/if}
          </div>
          <div class="small">{jobMessage(j)}</div>
          {#if j.status === "printing" && j.progress !== null}
            <div class="bar"><div style="width: {Math.round((j.progress ?? 0) * 100)}%"></div></div>
          {/if}
          {#if j.mine && (j.status === "pending" || j.status === "queued")}
            <button class="small" onclick={() => cancel(j)}>{t("Cancel")}</button>
          {/if}
        </div>
      </div>
    {/each}
  </div>

  <h2>{t("Recently finished")}</h2>
  <table class="list">
    <thead><tr><th>{t("Sheet")}</th><th>{t("By")}</th><th>{t("Status")}</th><th>{t("Message")}</th><th>{t("Time")}</th></tr></thead>
    <tbody>
      {#each recent as j (j.id)}
        <tr class:mine={j.mine}>
          <td>
            {j.details ? j.name : t("Someone else's sheet")}
            {#if j.note}<div class="note small">“{j.note}”</div>{/if}
          </td>
          <td>{j.details ? j.owner || "—" : "—"}</td>
          <td><span class="badge {j.status}">{t(STATUS_LABEL[j.status])}</span></td>
          <td class="small">{jobMessage(j)}</td>
          <td class="small">{when(j.finished_at ?? j.created_at)}</td>
        </tr>
      {:else}
        <tr><td colspan="5" class="muted">{t("No finished jobs yet.")}</td></tr>
      {/each}
    </tbody>
  </table>
</div>

<style>
  .page {
    padding: 20px 28px;
    overflow-y: auto;
    flex: 1;
    max-width: 1200px;
    margin: 0 auto;
    width: 100%;
  }
  .printer-card {
    display: flex;
    gap: 12px;
    align-items: center;
    padding: 12px 16px;
    border-radius: 10px;
    background: var(--panel);
    border: 1px solid var(--border);
  }
  .dot {
    width: 14px;
    height: 14px;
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
  @keyframes pulse {
    50% {
      opacity: 0.4;
    }
  }
  .pname {
    font-weight: 600;
  }
  h2 {
    font-size: 16px;
    margin: 22px 0 10px;
  }
  .cards {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(330px, 1fr));
    gap: 12px;
  }
  .job {
    display: flex;
    gap: 12px;
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 10px;
  }
  .job.mine {
    border-color: var(--accent);
  }
  .noprev {
    width: 90px;
    height: 150px;
    display: grid;
    place-items: center;
    font-size: 22px;
    background: var(--bg);
    border: 1px dashed var(--border);
    border-radius: 4px;
    flex: none;
  }
  .you {
    color: var(--accent);
    font-weight: 600;
  }
  .job img {
    width: 90px;
    height: 150px;
    object-fit: contain;
    background: #fff;
    border: 1px solid var(--border);
  }
  .info {
    display: flex;
    flex-direction: column;
    gap: 5px;
    min-width: 0;
  }
  .title {
    font-weight: 600;
  }
  .note {
    font-style: italic;
    color: var(--muted);
    margin-top: 2px;
    overflow-wrap: anywhere;
  }
  .status {
    display: flex;
    gap: 8px;
    align-items: center;
  }
  .small {
    font-size: 12.5px;
  }
  .bar {
    height: 6px;
    background: var(--border);
    border-radius: 3px;
    overflow: hidden;
  }
  .bar div {
    height: 100%;
    background: var(--accent);
    transition: width 0.4s;
  }
  tr.mine td:first-child {
    font-weight: 600;
  }
</style>
