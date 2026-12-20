<script lang="ts">
  import { api } from "../lib/api";
  import { STATUS_LABEL } from "../lib/jobs";
  import { studio } from "../lib/state.svelte";
  import type { Job, PrinterStatus, StudioSettings } from "../lib/types";

  let pin = $state("");
  let pin2 = $state("");
  let loggingIn = $state(false);
  let printer = $state<PrinterStatus | null>(null);
  let settings = $state<StudioSettings | null>(null);
  let tab = $state<"approve" | "queue" | "settings">("approve");
  let zoomJob = $state<string | null>(null);
  let pinOld = $state("");
  let pinNew = $state("");

  const staff = $derived(!!studio.info?.staff);
  const pending = $derived(studio.jobs.filter((j) => j.status === "pending").reverse());
  const queue = $derived(studio.jobs.filter((j) => j.status === "queued" || j.status === "printing").reverse());
  const history = $derived(studio.jobs.filter((j) => !["pending", "queued", "printing"].includes(j.status)).slice(0, 60));

  async function login() {
    loggingIn = true;
    try {
      if (!studio.info?.pin_set) {
        if (pin.length < 4 || pin !== pin2) {
          studio.toast("PINs must match and have at least 4 digits.", "error");
          return;
        }
        await api.setupPin(pin);
      } else {
        await api.login(pin);
      }
      pin = pin2 = "";
      await studio.refreshInfo();
      await loadSettings();
    } catch (e) {
      studio.error(e);
    } finally {
      loggingIn = false;
    }
  }

  async function logout() {
    await studio.staffLogout();
    studio.setView("editor");
  }

  // Staff walked away with the Staff tab open: log out after a while without input.
  const IDLE_LOGOUT_MS = 3 * 60_000;
  $effect(() => {
    if (!staff) return;
    let timer = setTimeout(expire, IDLE_LOGOUT_MS);
    function expire() {
      studio.toast("Logged out of the staff pages after 3 minutes without activity.");
      void logout();
    }
    function bump() {
      clearTimeout(timer);
      timer = setTimeout(expire, IDLE_LOGOUT_MS);
    }
    const events = ["pointerdown", "pointermove", "keydown", "wheel"] as const;
    for (const e of events) window.addEventListener(e, bump, { passive: true });
    return () => {
      clearTimeout(timer);
      for (const e of events) window.removeEventListener(e, bump);
    };
  });

  async function loadSettings() {
    try {
      settings = await api.settings();
    } catch {
      settings = null;
    }
  }

  $effect(() => {
    if (staff) void loadSettings();
  });

  $effect(() => {
    let stop = false;
    const tick = async () => {
      try {
        printer = await api.printer();
      } catch {
        printer = null;
      }
      if (!stop) setTimeout(tick, 4000);
    };
    void tick();
    return () => (stop = true);
  });

  async function act(fn: () => Promise<unknown>, okMsg?: string) {
    try {
      await fn();
      await studio.loadJobs();
      if (okMsg) studio.toast(okMsg, "ok");
    } catch (e) {
      studio.error(e);
    }
  }

  function reject(j: Job) {
    const reason = prompt(`Reason for rejecting “${j.name}” (shown to ${j.owner || "the submitter"}):`, "");
    if (reason === null) return;
    void act(() => api.rejectJob(j.id, reason), "Job rejected.");
  }

  async function saveSettings() {
    if (!settings) return;
    try {
      settings = await api.saveSettings($state.snapshot(settings));
      await studio.refreshInfo();
      studio.toast("Settings saved.", "ok");
    } catch (e) {
      studio.error(e);
    }
  }

  async function changePin() {
    try {
      await api.changePin(pinOld, pinNew);
      pinOld = pinNew = "";
      studio.toast("PIN changed.", "ok");
    } catch (e) {
      studio.error(e);
    }
  }

  function time(t: number | null): string {
    return t ? new Date(t * 1000).toLocaleString([], { dateStyle: "short", timeStyle: "short" }) : "";
  }
</script>

<div class="page">
  {#if !studio.info?.staff_host}
    <p class="muted">Staff functions are only available at the kiosk itself.</p>
  {:else if !staff}
    <div class="login">
      <h2>{studio.info?.pin_set ? "Staff login" : "Set up the staff PIN"}</h2>
      {#if !studio.info?.pin_set}
        <p class="muted">Choose a PIN for FabLab staff. It is needed to approve prints and change settings.</p>
      {/if}
      <!-- svelte-ignore a11y_autofocus -->
      <input type="password" inputmode="numeric" placeholder="PIN" bind:value={pin} autofocus onkeydown={(e) => e.key === "Enter" && login()} />
      {#if !studio.info?.pin_set}
        <input type="password" inputmode="numeric" placeholder="Repeat PIN" bind:value={pin2} onkeydown={(e) => e.key === "Enter" && login()} />
      {/if}
      <button class="primary" disabled={loggingIn || pin.length < 4} onclick={login}>{studio.info?.pin_set ? "Log in" : "Set PIN"}</button>
    </div>
  {:else}
    <div class="head">
      <div class="printer-card {printer?.state ?? 'unknown'}">
        <div class="dot"></div>
        <div>
          <div class="pname">{printer?.label ?? "…"}{printer?.simulated ? "" : ""}</div>
          <div class="muted small">{printer?.detail ?? printer?.alerts ?? printer?.sub_state ?? ""}</div>
        </div>
      </div>
      <nav class="seg">
        <button class:on={tab === "approve"} onclick={() => (tab = "approve")}>To approve ({pending.length})</button>
        <button class:on={tab === "queue"} onclick={() => (tab = "queue")}>Queue &amp; history</button>
        <button class:on={tab === "settings"} onclick={() => (tab = "settings")}>Settings</button>
      </nav>
      <button class="ghost" onclick={logout}>Log out</button>
    </div>

    {#if tab === "approve"}
      {#if !pending.length}
        <p class="muted">No jobs waiting for approval.</p>
      {/if}
      {#each pending as j (j.id)}
        {@const errs = j.issues.filter((i) => i.level === "error")}
        {@const warns = j.issues.filter((i) => i.level === "warning")}
        <div class="approval">
          <button class="shot" onclick={() => (zoomJob = j.id)} title="Enlarge">
            <img src="/api/jobs/{j.id}/preview.png" alt="Print preview with cut paths" />
          </button>
          <div class="details">
            <h3>{j.name}</h3>
            <div>By <strong>{j.owner || "anonymous"}</strong> · {time(j.created_at)} · {j.count} stickers · {j.media}</div>
            {#if j.note}<div class="note">“{j.note}”</div>{/if}
            <ul class="facts">
              {#if j.cut}
                <li class:bad={!j.cut.ok}>Cut file check: {j.cut.ok ? "passed" : "FAILED"}</li>
                <li>{j.cut.paths} cut paths · {(j.cut.cut_length_mm / 1000).toFixed(2)} m total · knife pressure {j.cut.kp_values.join(", ")}</li>
                {#each j.cut.errors as e}<li class="bad">{e}</li>{/each}
              {:else}
                <li>Print only (no cutting)</li>
              {/if}
              <li>Print file {(j.jpeg_bytes / 1024).toFixed(0)} KB</li>
              {#each errs as i}<li class="bad">⛔ {i.message}</li>{/each}
              {#each warns as i}<li class="warn">⚠ {i.message}</li>{/each}
            </ul>
            <p class="muted small">The red lines in the preview are drawn from the actual cut file that will be sent to the printer.</p>
            <div class="row">
              <button class="primary" disabled={!!j.cut && !j.cut.ok} onclick={() => act(() => api.approveJob(j.id), "Approved, it will print next.")}>✓ Approve &amp; print</button>
              <button class="danger" onclick={() => reject(j)}>Reject…</button>
              <a class="button ghost small" href="/api/jobs/{j.id}/files/print.jpg" target="_blank">print.jpg</a>
              {#if j.cut}<a class="button ghost small" href="/api/jobs/{j.id}/files/cut.plt" target="_blank">cut.plt</a>{/if}
            </div>
          </div>
        </div>
      {/each}
    {:else if tab === "queue"}
      <table class="list">
        <thead><tr><th>Sheet</th><th>By</th><th>Status</th><th>Message</th><th>Submitted</th><th></th></tr></thead>
        <tbody>
          {#each [...queue, ...history] as j (j.id)}
            <tr>
              <td>
                <button class="link" onclick={() => (zoomJob = j.id)}>{j.name}</button>
                {#if j.note}<div class="note small">“{j.note}”</div>{/if}
              </td>
              <td>{j.owner || "—"}</td>
              <td><span class="badge {j.status}">{STATUS_LABEL[j.status]}</span></td>
              <td class="small">{j.message}</td>
              <td class="small">{time(j.created_at)}</td>
              <td class="row end">
                {#if j.status === "queued"}
                  <button class="small" onclick={() => act(() => api.rejectJob(j.id, "Withdrawn by staff"))}>Withdraw</button>
                {/if}
                {#if j.status === "failed"}
                  <button class="small primary" onclick={() => act(() => api.retryJob(j.id), "Queued again.")}>Retry</button>
                {/if}
                {#if j.status !== "printing"}
                  <button class="small ghost" title="Delete job and its files" onclick={() => confirm("Delete this job?") && act(() => api.deleteJob(j.id))}>🗑</button>
                {/if}
              </td>
            </tr>
          {:else}
            <tr><td colspan="6" class="muted">No jobs.</td></tr>
          {/each}
        </tbody>
      </table>
    {:else if settings}
      <div class="settings">
        <fieldset>
          <legend>Cutting</legend>
          <label>Knife pressure (kiss cut) <input type="number" min="1" max={settings.kp_max} bind:value={settings.kp} /></label>
          <label>Highest knife pressure allowed in any cut file <input type="number" min="1" max="100" bind:value={settings.kp_max} /></label>
          <label>Keep cutlines this far from the sheet edge <span><input type="number" min="1" max="20" step="0.5" bind:value={settings.edge_margin_mm} /> mm</span></label>
          <label>Print artwork beyond its cutline (bleed) <span><input type="number" min="0" max="5" step="0.25" bind:value={settings.bleed_mm} /> mm</span></label>
          <label>Max. total cut length per sheet <span><input type="number" min="1000" step="1000" bind:value={settings.max_cut_length_mm} /> mm</span></label>
        </fieldset>
        <fieldset>
          <legend>Perforation (pop-out) cut</legend>
          <label class="check"><input type="checkbox" bind:checked={settings.perf_enabled} /> Perforate the backing along every cutline</label>
          <label>Perforation knife pressure <input type="number" min="1" max={settings.kp_max} bind:value={settings.perf_kp} /></label>
          <label>Dash length <span><input type="number" min="0.5" step="0.5" bind:value={settings.perf_dash_mm} /> mm</span></label>
          <label>Bridge length <span><input type="number" min="0.01" step="0.01" bind:value={settings.perf_gap_mm} /> mm</span></label>
          <p class="muted small">Perforation cuts through the backing paper and wears the cutting strip faster.</p>
        </fieldset>
        <fieldset>
          <legend>Kiosk</legend>
          <label>Title <input bind:value={settings.kiosk_title} maxlength="60" /></label>
          <label>Default sticker width <span><input type="number" min="5" max="180" bind:value={settings.default_sticker_width_mm} /> mm</span></label>
          <label>Default gap between stickers <span><input type="number" min="0" max="20" step="0.5" bind:value={settings.default_spacing_mm} /> mm</span></label>
          <label class="check"><input type="checkbox" bind:checked={settings.require_approval} /> Jobs need staff approval (when off, jobs sent from this kiosk print directly)</label>
        </fieldset>
        <div class="row"><button class="primary" onclick={saveSettings}>Save settings</button></div>
        <fieldset>
          <legend>Change PIN</legend>
          <label>Current PIN <input type="password" bind:value={pinOld} /></label>
          <label>New PIN <input type="password" bind:value={pinNew} /></label>
          <div class="row"><button disabled={pinNew.length < 4} onclick={changePin}>Change PIN</button></div>
        </fieldset>
        <p class="muted small">Printer backend: {studio.info?.printer_backend} · version {studio.info?.version}</p>
      </div>
    {/if}
  {/if}
</div>

{#if zoomJob}
  <div class="lightbox" onclick={() => (zoomJob = null)} role="presentation">
    <img src="/api/jobs/{zoomJob}/preview.png" alt="Job preview" />
  </div>
{/if}

<style>
  .page {
    padding: 20px 28px;
    overflow-y: auto;
    flex: 1;
    max-width: 1300px;
    margin: 0 auto;
    width: 100%;
  }
  .login {
    max-width: 320px;
    margin: 60px auto;
    display: flex;
    flex-direction: column;
    gap: 10px;
  }
  .head {
    display: flex;
    gap: 16px;
    align-items: center;
    margin-bottom: 18px;
    flex-wrap: wrap;
  }
  .printer-card {
    display: flex;
    gap: 10px;
    align-items: center;
    padding: 8px 14px;
    border-radius: 10px;
    background: var(--panel);
    border: 1px solid var(--border);
    min-width: 240px;
  }
  .dot {
    width: 12px;
    height: 12px;
    border-radius: 50%;
    background: #94a3b8;
  }
  .ready .dot {
    background: #16a34a;
  }
  .busy .dot {
    background: #3b82f6;
  }
  .error .dot,
  .disconnected .dot {
    background: #dc2626;
  }
  .pname {
    font-weight: 600;
  }
  .seg {
    display: flex;
    border: 1px solid var(--border);
    border-radius: 8px;
    overflow: hidden;
    flex: 1;
    max-width: 560px;
  }
  .seg button {
    flex: 1;
    border: none;
    border-radius: 0;
    background: var(--panel);
  }
  .seg button + button {
    border-left: 1px solid var(--border);
  }
  .seg button.on {
    background: var(--accent);
    color: #fff;
  }
  .approval {
    display: flex;
    gap: 18px;
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 14px;
    margin-bottom: 14px;
  }
  .shot {
    padding: 0;
    border: 1px solid var(--border);
    background: #fff;
    cursor: zoom-in;
  }
  .shot img {
    display: block;
    width: 200px;
  }
  .details {
    display: flex;
    flex-direction: column;
    gap: 8px;
  }
  h3 {
    margin: 0;
  }
  .note {
    background: var(--hover);
    padding: 6px 10px;
    border-radius: 6px;
    font-style: italic;
  }
  .facts {
    margin: 0;
    padding-left: 18px;
    font-size: 13.5px;
  }
  .facts .bad {
    color: var(--danger);
    font-weight: 600;
  }
  .facts .warn {
    color: #b45309;
  }
  .small {
    font-size: 12.5px;
  }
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
  fieldset label {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 12px;
  }
  fieldset label.check {
    justify-content: flex-start;
  }
  fieldset input[type="number"] {
    width: 90px;
  }
  .lightbox {
    position: fixed;
    inset: 0;
    background: rgba(0, 0, 0, 0.7);
    display: grid;
    place-items: center;
    z-index: 200;
    cursor: zoom-out;
  }
  .lightbox img {
    max-height: 94vh;
    max-width: 94vw;
    background: #fff;
  }
</style>
