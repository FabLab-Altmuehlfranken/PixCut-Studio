<script lang="ts">
  import { api } from "../lib/api";
  import { dateTime, num, serverText, t, tn } from "../lib/i18n.svelte";
  import { SHAPES } from "../lib/defaults";
  import { jobMessage, STATUS_LABEL } from "../lib/jobs";
  import { studio } from "../lib/state.svelte";
  import type { Job, PrinterStatus, StudioSettings } from "../lib/types";

  let pin = $state("");
  let pin2 = $state("");
  let loggingIn = $state(false);
  let printer = $state<PrinterStatus | null>(null);
  let settings = $state<StudioSettings | null>(null);
  let staffHosts = $state(""); // settings.staff_hosts as text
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
          studio.toast(t("PINs must match and have at least 4 digits."), "error");
          return;
        }
        await api.setupPin(pin);
      } else {
        await api.login(pin);
      }
      pin = pin2 = "";
      await studio.refreshAll(); // staff may see more than this device alone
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
  const idleMinutes = $derived(studio.info?.staff_idle_minutes ?? 3);
  $effect(() => {
    if (!staff) return;
    const minutes = idleMinutes;
    let timer = setTimeout(expire, minutes * 60_000);
    function expire() {
      studio.toast(tn(minutes, "Logged out of the staff pages after {n} minute without activity.", "Logged out of the staff pages after {n} minutes without activity."));
      void logout();
    }
    function bump() {
      clearTimeout(timer);
      timer = setTimeout(expire, minutes * 60_000);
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
      staffHosts = settings.staff_hosts.join(", ");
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

  function mediaLabel(key: string): string {
    return serverText(studio.info?.media.find((m) => m.key === key)?.label ?? key);
  }

  function reject(j: Job) {
    const reason = prompt(
      t("Reason for rejecting “{name}” (shown to {owner}):", { name: j.name, owner: j.owner || t("the submitter") }),
      "",
    );
    if (reason === null) return;
    void act(() => api.rejectJob(j.id, reason), t("Job rejected."));
  }

  async function saveSettings() {
    if (!settings) return;
    try {
      const staff_hosts = staffHosts.split(/[\s,;]+/).filter(Boolean);
      settings = await api.saveSettings({ ...$state.snapshot(settings), staff_hosts });
      staffHosts = settings.staff_hosts.join(", ");
      await studio.refreshAll();
      studio.toast(t("Settings saved."), "ok");
    } catch (e) {
      studio.error(e);
    }
  }

  async function changePin() {
    try {
      await api.changePin(pinOld, pinNew);
      pinOld = pinNew = "";
      studio.toast(t("PIN changed."), "ok");
    } catch (e) {
      studio.error(e);
    }
  }

  function time(seconds: number | null): string {
    return seconds ? dateTime(seconds, { dateStyle: "short", timeStyle: "short" }) : "";
  }
</script>

<div class="page">
  {#if !studio.info?.staff_host}
    <p class="muted">{t("Staff functions are not available on this device.")}</p>
  {:else if !studio.info.pin_set && !studio.info.kiosk}
    <p class="muted">{t("The staff PIN has to be set at the kiosk first.")}</p>
  {:else if !staff}
    <div class="login">
      <h2>{t(studio.info?.pin_set ? "Staff login" : "Set up the staff PIN")}</h2>
      {#if !studio.info?.pin_set}
        <p class="muted">{t("Choose a PIN for FabLab staff. It is needed to approve prints and change settings.")}</p>
      {/if}
      <!-- svelte-ignore a11y_autofocus -->
      <input type="password" inputmode="numeric" placeholder={t("PIN")} bind:value={pin} autofocus onkeydown={(e) => e.key === "Enter" && login()} />
      {#if !studio.info?.pin_set}
        <input type="password" inputmode="numeric" placeholder={t("Repeat PIN")} bind:value={pin2} onkeydown={(e) => e.key === "Enter" && login()} />
      {/if}
      <button class="primary" disabled={loggingIn || pin.length < 4} onclick={login}>{t(studio.info?.pin_set ? "Log in" : "Set PIN")}</button>
    </div>
  {:else}
    <div class="head">
      <div class="printer-card {printer?.state ?? 'unknown'}">
        <div class="dot"></div>
        <div>
          <div class="pname">{printer ? serverText(printer.label) : "…"}</div>
          <div class="muted small">{serverText(printer?.detail ?? printer?.alerts ?? printer?.sub_state)}</div>
        </div>
      </div>
      <nav class="seg">
        <button class:on={tab === "approve"} onclick={() => (tab = "approve")}>{t("To approve ({n})", { n: pending.length })}</button>
        <button class:on={tab === "queue"} onclick={() => (tab = "queue")}>{t("Queue & history")}</button>
        <button class:on={tab === "settings"} onclick={() => (tab = "settings")}>{t("Settings")}</button>
      </nav>
      <button class="ghost" onclick={logout}>{t("Log out")}</button>
    </div>

    {#if tab === "approve"}
      {#if !pending.length}
        <p class="muted">{t("No jobs waiting for approval.")}</p>
      {/if}
      {#each pending as j (j.id)}
        {@const errs = j.issues.filter((i) => i.level === "error")}
        {@const warns = j.issues.filter((i) => i.level === "warning")}
        <div class="approval">
          <button class="shot" onclick={() => (zoomJob = j.id)} title={t("Enlarge")}>
            <img src="/api/jobs/{j.id}/preview.png" alt={t("Print preview with cut paths")} />
          </button>
          <div class="details">
            <h3>{j.name}</h3>
            <div>{t("By")} <strong>{j.owner || t("anonymous")}</strong> · {time(j.created_at)} · {tn(j.count, "{n} sticker", "{n} stickers")} · {mediaLabel(j.media)}</div>
            {#if j.note}<div class="note">“{j.note}”</div>{/if}
            <ul class="facts">
              {#if j.cut}
                <li class:bad={!j.cut.ok}>{t(j.cut.ok ? "Cut file check: passed" : "Cut file check: FAILED")}</li>
                <li>
                  {tn(
                    j.cut.paths,
                    "{n} cut path · {length} m total · knife pressure {kp}",
                    "{n} cut paths · {length} m total · knife pressure {kp}",
                    { length: num(j.cut.cut_length_mm / 1000, 2), kp: j.cut.kp_values.join(", ") },
                  )}
                </li>
                {#each j.cut.errors as e}<li class="bad">{serverText(e)}</li>{/each}
              {:else}
                <li>{t("Print only (no cutting)")}</li>
              {/if}
              <li>{t("Print file {kb} KB", { kb: num(j.jpeg_bytes / 1024, 0) })}</li>
              {#each errs as i}<li class="bad">⛔ {serverText(i.message)}</li>{/each}
              {#each warns as i}<li class="warn">⚠ {serverText(i.message)}</li>{/each}
            </ul>
            <p class="muted small">{t("The red lines in the preview are drawn from the actual cut file that will be sent to the printer.")}</p>
            <div class="row">
              <button class="primary" disabled={!!j.cut && !j.cut.ok} onclick={() => act(() => api.approveJob(j.id), t("Approved, it will print next."))}>✓ {t("Approve & print")}</button>
              <button class="danger" onclick={() => reject(j)}>{t("Reject…")}</button>
              <a class="button ghost small" href="/api/jobs/{j.id}/files/print.jpg" target="_blank">print.jpg</a>
              {#if j.cut}<a class="button ghost small" href="/api/jobs/{j.id}/files/cut.plt" target="_blank">cut.plt</a>{/if}
            </div>
          </div>
        </div>
      {/each}
    {:else if tab === "queue"}
      <table class="list">
        <thead><tr><th>{t("Sheet")}</th><th>{t("By")}</th><th>{t("Status")}</th><th>{t("Message")}</th><th>{t("Submitted")}</th><th></th></tr></thead>
        <tbody>
          {#each [...queue, ...history] as j (j.id)}
            <tr>
              <td>
                <button class="link" onclick={() => (zoomJob = j.id)}>{j.name}</button>
                {#if j.note}<div class="note small">“{j.note}”</div>{/if}
              </td>
              <td>{j.owner || "—"}</td>
              <td><span class="badge {j.status}">{t(STATUS_LABEL[j.status])}</span></td>
              <td class="small">{jobMessage(j)}</td>
              <td class="small">{time(j.created_at)}</td>
              <td class="row end">
                {#if j.status === "queued"}
                  <button class="small" onclick={() => act(() => api.rejectJob(j.id, "Withdrawn by staff"))}>{t("Withdraw")}</button>
                {/if}
                {#if j.status === "failed"}
                  <button class="small primary" onclick={() => act(() => api.retryJob(j.id), t("Queued again."))}>{t("Retry")}</button>
                {/if}
                {#if j.status !== "printing"}
                  <button class="small ghost" title={t("Delete job and its files")} onclick={() => confirm(t("Delete this job?")) && act(() => api.deleteJob(j.id))}>🗑</button>
                {/if}
              </td>
            </tr>
          {:else}
            <tr><td colspan="6" class="muted">{t("No jobs.")}</td></tr>
          {/each}
        </tbody>
      </table>
    {:else if settings}
      <div class="settings">
        <fieldset>
          <legend>{t("Cutting")}</legend>
          <label>{t("Knife pressure (kiss cut)")} <input type="number" min="1" max={settings.kp_max} bind:value={settings.kp} /></label>
          <label>{t("Highest knife pressure allowed in any cut file")} <input type="number" min="1" max="100" bind:value={settings.kp_max} /></label>
          <label>{t("Keep cutlines this far from the sheet edge")} <span><input type="number" min="1" max="20" step="0.5" bind:value={settings.edge_margin_mm} /> mm</span></label>
          <label>{t("Print artwork beyond its cutline (bleed)")} <span><input type="number" min="0" max="5" step="0.25" bind:value={settings.bleed_mm} /> mm</span></label>
          <label>{t("Max. total cut length per sheet")} <span><input type="number" min="1000" step="1000" bind:value={settings.max_cut_length_mm} /> mm</span></label>
        </fieldset>
        <fieldset>
          <legend>{t("Perforation (pop-out) cut")}</legend>
          <label class="check"><input type="checkbox" bind:checked={settings.perf_enabled} /> {t("Perforate the backing along every cutline")}</label>
          <label>{t("Perforation knife pressure")} <input type="number" min="1" max={settings.kp_max} bind:value={settings.perf_kp} /></label>
          <label>{t("Dash length")} <span><input type="number" min="0.5" step="0.5" bind:value={settings.perf_dash_mm} /> mm</span></label>
          <label>{t("Bridge length")} <span><input type="number" min="0.01" step="0.01" bind:value={settings.perf_gap_mm} /> mm</span></label>
          <p class="muted small">{t("Perforation cuts through the backing paper and wears the cutting strip faster.")}</p>
        </fieldset>
        <fieldset>
          <legend>{t("Kiosk")}</legend>
          <label>{t("Title")} <input bind:value={settings.kiosk_title} maxlength="60" /></label>
          <label>{t("Default sticker width")} <span><input type="number" min="5" max="180" bind:value={settings.default_sticker_width_mm} /> mm</span></label>
          <label>{t("Default gap between stickers")} <span><input type="number" min="0" max="20" step="0.5" bind:value={settings.default_spacing_mm} /> mm</span></label>
          <label>{t("Default cutline shape")}
            <select bind:value={settings.default_cut_shape}>
              {#each SHAPES as s (s.key)}<option value={s.key}>{t(s.label)}</option>{/each}
            </select>
          </label>
          <p class="muted small">{t("Applies to newly added images; each image can still be changed. An SVG's own cutline is used instead, except with “Don't cut”.")}</p>
        </fieldset>
        <fieldset>
          <legend>{t("Print approval")}</legend>
          <label>{t("Staff must approve")}
            <select bind:value={settings.approval}>
              <option value="all">{t("every job")}</option>
              <option value="remote">{t("jobs from other devices, not from the kiosk")}</option>
              <option value="none">{t("nothing: every job prints directly")}</option>
            </select>
          </label>
          {#if settings.approval === "none"}
            <p class="muted small">{t("Anyone who can open this page can then print without asking. Every cut file is still checked automatically.")}</p>
          {/if}
        </fieldset>
        <fieldset>
          <legend>{t("Who sees what")}</legend>
          <label>{t("New images are visible to")}
            <select bind:value={settings.upload_visibility}>
              <option value="kiosk">{t("everyone if added at the kiosk, else only their browser")}</option>
              <option value="shared">{t("everyone")}</option>
              <option value="private">{t("only the browser that added them")}</option>
            </select>
          </label>
          <label>{t("Drafts are visible to")}
            <select bind:value={settings.draft_visibility}>
              <option value="private">{t("only the browser that made them")}</option>
              <option value="shared">{t("everyone, who can also change and delete them")}</option>
            </select>
          </label>
          {#if settings.draft_visibility === "shared" && settings.upload_visibility !== "shared"}
            <p class="muted small">{t("Private images in a shared draft are missing for others. Make new images visible to everyone to avoid that.")}</p>
          {/if}
          <label>{t("Names and previews in the print queue are visible to")}
            <select bind:value={settings.queue_visibility}>
              <option value="private">{t("only the submitter and staff")}</option>
              <option value="shared">{t("everyone")}</option>
            </select>
          </label>
          <label class="check"><input type="checkbox" bind:checked={settings.kiosk_sees_all} /> {t("The kiosk shows everyone's private images, drafts and jobs without a staff login")}</label>
          <p class="muted small">{t("Changes to image visibility apply to new images. Existing ones stay as they are.")}</p>
        </fieldset>
        <fieldset>
          <legend>{t("Staff access")}</legend>
          <label>{t("Staff can log in from")}
            <select bind:value={settings.staff_access}>
              <option value="kiosk">{t("the kiosk only")}</option>
              <option value="listed">{t("the kiosk and listed devices")}</option>
              <option value="any">{t("any device")}</option>
            </select>
          </label>
          {#if settings.staff_access === "listed"}
            <label>{t("Addresses or networks, separated by commas")} <input bind:value={staffHosts} placeholder="192.168.1.20, 10.0.5.0/24" /></label>
          {/if}
          {#if settings.staff_access !== "kiosk"}
            <p class="muted small">{t("The PIN is always needed. It is sent unencrypted over the network, so choose a long one and only allow this on a network you trust.")}</p>
          {/if}
          <label>{t("Log out after this long without activity")} <span><input type="number" min="1" max="60" bind:value={settings.staff_idle_minutes} /> min</span></label>
        </fieldset>
        <div class="row"><button class="primary" onclick={saveSettings}>{t("Save settings")}</button></div>
        <fieldset>
          <legend>{t("Change PIN")}</legend>
          <label>{t("Current PIN")} <input type="password" bind:value={pinOld} /></label>
          <label>{t("New PIN")} <input type="password" bind:value={pinNew} /></label>
          <div class="row"><button disabled={pinNew.length < 4} onclick={changePin}>{t("Change PIN")}</button></div>
        </fieldset>
        <p class="muted small">{t("Printer backend: {backend} · version {version}", { backend: studio.info?.printer_backend ?? "", version: studio.info?.version ?? "" })}</p>
      </div>
    {/if}
  {/if}
</div>

{#if zoomJob}
  <div class="lightbox" onclick={() => (zoomJob = null)} role="presentation">
    <img src="/api/jobs/{zoomJob}/preview.png" alt={t("Job preview")} />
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
  fieldset select {
    max-width: 60%;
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
