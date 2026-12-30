<script lang="ts">
  // Small dialogs: your name, drafts browser, print preview, submit.
  import { api } from "../lib/api";
  import { dateTime, serverText, t, tn } from "../lib/i18n.svelte";
  import { randomName, studio } from "../lib/state.svelte";
  import type { DraftSummary } from "../lib/types";
  import Modal from "./Modal.svelte";

  const close = () => (studio.dialog = null);

  // ---- name
  let nameValue = $state(studio.user);

  // ---- drafts
  let drafts = $state<DraftSummary[]>([]);
  let draftFilter = $state<"mine" | "all">(studio.info?.kiosk ? "all" : "mine");
  let importInput: HTMLInputElement | undefined = $state();
  async function loadDrafts() {
    try {
      drafts = await api.drafts();
    } catch (e) {
      studio.error(e);
    }
  }
  $effect(() => {
    if (studio.dialog === "drafts") void loadDrafts();
  });
  // the server only returns other browsers' drafts to the kiosk
  const shownDrafts = $derived(draftFilter === "mine" ? drafts.filter((d) => d.mine) : drafts);

  async function importDraft(files: FileList | null) {
    if (!files?.length) return;
    studio.busy = t("Importing…");
    try {
      const d = await api.importDraft(files[0], studio.user, t("Imported"));
      await studio.loadLibrary();
      await studio.openDraft(d.id);
      close();
      studio.toast(t("Imported “{name}”.", { name: d.name }), "ok");
    } catch (e) {
      studio.error(e);
    } finally {
      studio.busy = null;
    }
  }

  async function removeDraft(d: DraftSummary) {
    if (!confirm(t("Delete the draft “{name}”?", { name: d.name }))) return;
    await api.deleteDraft(d.id);
    if (d.id === studio.draftId) await studio.newDraft();
    await loadDrafts();
  }

  async function duplicateDraft(d: DraftSummary) {
    const nd = await api.duplicateDraft(d.id, studio.user, t("copy"));
    await studio.openDraft(nd.id);
    close();
  }

  // ---- preview
  let previewUrl = $state<string | null>(null);
  let previewCut = $state(true);
  $effect(() => {
    if (studio.dialog !== "preview") return;
    const cut = previewCut;
    let url: string | null = null;
    previewUrl = null;
    api
      .render($state.snapshot(studio.sheet), cut)
      .then((b) => (previewUrl = url = URL.createObjectURL(b)))
      .catch((e) => studio.error(e));
    return () => {
      if (url) URL.revokeObjectURL(url);
    };
  });

  // ---- submit
  let note = $state("");
  let submitted = $state<{ id: string; status: string } | null>(null);
  async function submit() {
    const job = await studio.submit(note);
    if (job) {
      submitted = job;
      note = "";
    }
  }
  $effect(() => {
    if (studio.dialog !== "submit") submitted = null;
  });
</script>

{#if studio.dialog === "name"}
  <Modal title={t("Your name")} onclose={close}>
    <p>
      {t("Staff see this name on your print jobs, so they know whose print it is.")}
      {t(studio.info?.names_shared ? "Other visitors can see it too." : "Other visitors never see it.")}
      {t(
        "It's just a label: your private images and drafts belong to this browser, not to the name, so you can change it any time.",
      )}
    </p>
    <!-- svelte-ignore a11y_autofocus -->
    <input
      class="full"
      bind:value={nameValue}
      placeholder={t("Your name")}
      maxlength="64"
      autofocus
      onkeydown={(e) => e.key === "Enter" && (studio.setUser(nameValue), close())}
    />
    <button class="ghost small" onclick={() => (nameValue = randomName())}>🎲 {t("Random name")}</button>
    {#snippet footer()}
      <button onclick={close}>{t("Cancel")}</button>
      <button class="primary" onclick={() => (studio.setUser(nameValue), close())}>{t("Save")}</button>
    {/snippet}
  </Modal>
{:else if studio.dialog === "about"}
  <Modal title={t("About PixCut Studio")} onclose={close}>
    <p>
      <strong>PixCut Studio</strong> {studio.info?.version}
      {t("is a sticker sheet studio and print server for the Liene PixCut S1 and Cricut StickerPix Print+Cut.")}
    </p>
    <p>
      {t("It is free software under the")}
      <strong>GNU Affero General Public License v3.0 or later</strong>{t(
        ": you may use, study, change and share it. If you run a changed version for others, you must offer them its source code too.",
      )}
    </p>
    <p class="source">
      {t("Source code:")}
      {#if studio.info?.kiosk}
        <!-- at the kiosk a link would navigate the full-screen browser away from the app -->
        <code>{studio.info.source_url}</code>
      {:else}
        <a href={studio.info?.source_url} target="_blank" rel="noopener noreferrer">{studio.info?.source_url}</a>
      {/if}
    </p>
    <p class="muted small">
      {t(
        "The printer protocol code is based on the MIT-licensed reference implementation by Dan Browder / Art Hax LLC.",
      )}
    </p>
    {#snippet footer()}
      <button class="primary" onclick={close}>{t("Close")}</button>
    {/snippet}
  </Modal>
{:else if studio.dialog === "drafts"}
  <Modal title={t("Drafts")} wide onclose={close}>
    <div class="row between">
      {#if studio.info?.sees_all_drafts}
        <div class="seg">
          <button class:on={draftFilter === "all"} onclick={() => (draftFilter = "all")}>{t("All drafts")}</button>
          <button class:on={draftFilter === "mine"} onclick={() => (draftFilter = "mine")}>{t(studio.info.kiosk ? "Kiosk's own" : "My drafts")}</button>
        </div>
      {:else}
        <p class="muted small">{t("Your drafts are saved for this browser only. Export one to continue on another device.")}</p>
      {/if}
      <div class="row">
        <button onclick={() => importInput?.click()}>{t("Import .pixcut…")}</button>
        <input bind:this={importInput} type="file" accept=".pixcut,application/zip" hidden onchange={(e) => importDraft(e.currentTarget.files)} />
      </div>
    </div>
    <table class="list">
      <thead><tr><th>{t("Name")}</th>{#if studio.info?.sees_all_drafts}<th>{t("By")}</th>{/if}<th>{t("Stickers")}</th><th>{t("Last change")}</th><th></th></tr></thead>
      <tbody>
        {#each shownDrafts as d (d.id)}
          <tr class:current={d.id === studio.draftId}>
            <td><button class="link" onclick={() => studio.openDraft(d.id).then(close)}>{d.name}</button></td>
            {#if studio.info?.sees_all_drafts}<td>{d.owner || "—"}</td>{/if}
            <td>{d.count}</td>
            <td>{dateTime(d.updated_at)}</td>
            <td class="row end">
              <button class="small" onclick={() => studio.openDraft(d.id).then(close)}>{t("Open")}</button>
              <button class="small" onclick={() => duplicateDraft(d)}>{t("Copy")}</button>
              <a class="button small" href="/api/drafts/{d.id}/export" download>{t("Export")}</a>
              <button class="small danger" onclick={() => removeDraft(d)}>{t("Delete")}</button>
            </td>
          </tr>
        {:else}
          <tr><td colspan={studio.info?.sees_all_drafts ? 5 : 4} class="muted">{t("No drafts yet. Sheets are saved automatically while you work.")}</td></tr>
        {/each}
      </tbody>
    </table>
  </Modal>
{:else if studio.dialog === "preview"}
  <Modal title={t("Print preview")} wide onclose={close}>
    <div class="preview">
      {#if previewUrl}
        <img src={previewUrl} alt={t("Print preview")} />
      {:else}
        <p class="muted">{t("Rendering…")}</p>
      {/if}
    </div>
    {#snippet footer()}
      <label class="check"><input type="checkbox" bind:checked={previewCut} /> {t("Show cutlines")}</label>
      <span class="spacer"></span>
      <button onclick={close}>{t("Close")}</button>
    {/snippet}
  </Modal>
{:else if studio.dialog === "submit"}
  <Modal title={t("Send to printer")} onclose={close}>
    {#if submitted}
      <p class="ok big">✓ {t("Your sheet is in the queue.")}</p>
      {#if submitted.status === "pending"}
        <p>{t("A staff member will check and approve it, then it prints automatically. You can follow it in the print queue.")}</p>
      {:else}
        <p>{t("It will print as soon as the printer is free.")}</p>
      {/if}
    {:else}
      <p>
        <strong>{studio.draftName}</strong> · {tn(studio.sheet.placements.length, "{n} sticker on {media}", "{n} stickers on {media}", { media: serverText(studio.media?.label) })}{#if studio.material} · {serverText(studio.material.name)}{/if}
      </p>
      {#if studio.issues.some((i) => i.level === "warning")}
        <div class="warnbox">
          {#each studio.issues.filter((i) => i.level === "warning") as i (i.code)}<div>⚠ {serverText(i.message)}</div>{/each}
        </div>
      {/if}
      {#if studio.material && !studio.material.loaded}
        <div class="warnbox">⚠ {t("No printer has this material loaded right now. The job waits until the staff load it.")}</div>
      {/if}
      <label class="stack">
        {t("Your name")}
        <input bind:value={studio.user} onchange={() => studio.setUser(studio.user)} placeholder={t(studio.info?.names_shared ? "Your name" : "Shown to staff only")} maxlength="64" />
      </label>
      <label class="stack">
        {t("Note for the staff (optional)")}
        <textarea bind:value={note} rows="2" maxlength="500" placeholder={t("e.g. I'll pick it up on Friday")}></textarea>
      </label>
      {#if studio.info?.require_approval}
        <p class="muted">{t("Prints are checked and approved by FabLab staff before they run.")}</p>
      {/if}
    {/if}
    {#snippet footer()}
      {#if submitted}
        <button onclick={() => (close(), studio.setView("queue"))}>{t("Open print queue")}</button>
        <button class="primary" onclick={close}>{t("Done")}</button>
      {:else}
        <button onclick={close}>{t("Cancel")}</button>
        <button class="primary" disabled={!!studio.busy || !studio.user.trim()} onclick={submit}>
          {studio.busy ?? t("Send to printer")}
        </button>
      {/if}
    {/snippet}
  </Modal>
{/if}

<style>
  .source code {
    word-break: break-all;
  }
  .full {
    width: 100%;
  }
  .between {
    justify-content: space-between;
    margin-bottom: 10px;
  }
  .seg {
    display: flex;
    border: 1px solid var(--border);
    border-radius: 7px;
    overflow: hidden;
  }
  .seg button {
    border: none;
    border-radius: 0;
    background: var(--panel);
  }
  .seg button.on {
    background: var(--accent);
    color: #fff;
  }
  tr.current td {
    background: var(--accent-soft);
  }
  .preview {
    display: grid;
    place-items: center;
    background: var(--canvas-bg);
    border-radius: 8px;
    padding: 12px;
  }
  .preview img {
    max-height: 70vh;
    max-width: 100%;
    box-shadow: var(--shadow);
  }
  .spacer {
    flex: 1;
  }
  .stack {
    display: flex;
    flex-direction: column;
    gap: 4px;
    margin: 10px 0;
  }
  .stack textarea {
    resize: vertical;
  }
  .warnbox {
    background: #fffbeb;
    border: 1px solid #fde68a;
    color: #92400e;
    padding: 8px 10px;
    border-radius: 6px;
    font-size: 13px;
  }
  .ok.big {
    font-size: 18px;
    color: var(--ok);
    font-weight: 600;
  }
</style>
