<script lang="ts">
  import { i18n, LANGUAGES, t, type Lang } from "../lib/i18n.svelte";
  import { studio } from "../lib/state.svelte";

  let editingName = $state(false);
  let nameInput = $state("");

  const saveLabel = $derived(
    {
      new: t("Not saved yet"),
      saved: t("Saved"),
      dirty: t("Unsaved changes"),
      saving: t("Saving…"),
      conflict: t("Conflict"),
      error: t("Save failed"),
    }[studio.saveState],
  );
  const pending = $derived(studio.jobs.filter((j) => j.status === "pending").length);
  const active = $derived(studio.jobs.filter((j) => j.status === "queued" || j.status === "printing").length);

  function startRename() {
    nameInput = studio.draftName;
    editingName = true;
  }

  async function finishRename() {
    editingName = false;
    if (nameInput.trim() && nameInput !== studio.draftName) await studio.rename(nameInput);
  }
</script>

<header class="topbar">
  <button class="brand" onclick={() => (studio.dialog = "about")} title={t("About PixCut Studio and its source code")}>
    ✂ {studio.info?.title ?? "PixCut Studio"}
  </button>

  <nav class="tabs">
    <button class:active={studio.view === "editor"} onclick={() => studio.setView("editor")}>{t("Editor")}</button>
    <button class:active={studio.view === "queue"} onclick={() => studio.setView("queue")}>
      {t("Print queue")} {#if active}<span class="pill">{active}</span>{/if}
    </button>
    {#if studio.info?.staff_host}
      <button class:active={studio.view === "staff"} onclick={() => studio.setView("staff")}>
        {t("Staff")} {#if pending}<span class="pill warn">{pending}</span>{/if}
      </button>
    {/if}
  </nav>

  {#if studio.view === "editor"}
    <div class="draft">
      {#if editingName}
        <!-- svelte-ignore a11y_autofocus -->
        <input
          class="name-input"
          bind:value={nameInput}
          autofocus
          maxlength="120"
          onblur={finishRename}
          onkeydown={(e) => {
            if (e.key === "Enter") (e.currentTarget as HTMLInputElement).blur();
            if (e.key === "Escape") editingName = false;
          }}
        />
      {:else}
        <button class="draft-name" onclick={startRename} title={t("Rename this sheet")}>{studio.draftName} ✎</button>
      {/if}
      <span class="save {studio.saveState}">{saveLabel}</span>
      {#if studio.saveState === "conflict"}
        <button class="small" onclick={() => studio.reloadDraft()}>{t("Load theirs")}</button>
        <button class="small primary" onclick={() => studio.saveAsCopy()}>{t("Keep mine as copy")}</button>
      {/if}
    </div>
    <div class="actions">
      <button class="icon" title={t("Undo (Ctrl+Z)")} disabled={!studio.canUndo} onclick={() => studio.undo()}>↶</button>
      <button class="icon" title={t("Redo (Ctrl+Shift+Z)")} disabled={!studio.canRedo} onclick={() => studio.redo()}>↷</button>
      <button onclick={() => studio.newDraft()}>{t("New")}</button>
      <button onclick={() => (studio.dialog = "drafts")}>{t("Drafts…")}</button>
    </div>
  {:else}
    <div class="spacer"></div>
  {/if}

  <select
    class="lang"
    aria-label={t("Language")}
    title={t("Language")}
    value={i18n.lang}
    onchange={(e) => studio.setLanguage(e.currentTarget.value as Lang)}
  >
    {#each LANGUAGES as l (l.key)}<option value={l.key} lang={l.key}>{l.label}</option>{/each}
  </select>
  <button class="user" onclick={() => (studio.dialog = "name")} title={t("Change your name")}>
    👤 {studio.user || t("Set your name")}
  </button>
</header>

<style>
  .topbar {
    display: flex;
    align-items: center;
    gap: 14px;
    padding: 8px 14px;
    background: var(--topbar);
    color: #fff;
    min-height: 52px;
  }
  .brand {
    font-weight: 700;
    font-size: 17px;
    white-space: nowrap;
    background: none;
    border: none;
    color: inherit;
    padding: 4px 2px;
    cursor: pointer;
  }
  .tabs {
    display: flex;
    gap: 4px;
  }
  .tabs button {
    background: transparent;
    color: #cbd5e1;
    border: none;
    padding: 7px 12px;
    border-radius: 7px;
  }
  .tabs button:hover {
    background: rgba(255, 255, 255, 0.08);
  }
  .tabs button.active {
    background: rgba(255, 255, 255, 0.16);
    color: #fff;
  }
  .pill {
    display: inline-block;
    min-width: 18px;
    padding: 0 5px;
    border-radius: 9px;
    background: #3b82f6;
    color: #fff;
    font-size: 11px;
    line-height: 18px;
    text-align: center;
  }
  .pill.warn {
    background: #f59e0b;
  }
  .draft {
    flex: 1;
    display: flex;
    align-items: center;
    gap: 10px;
    min-width: 0;
  }
  .draft-name {
    background: none;
    border: 1px solid transparent;
    color: #fff;
    font-size: 15px;
    font-weight: 600;
    padding: 5px 8px;
    max-width: 340px;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .draft-name:hover {
    border-color: rgba(255, 255, 255, 0.3);
  }
  .name-input {
    width: 300px;
  }
  .save {
    font-size: 12px;
    color: #94a3b8;
    white-space: nowrap;
  }
  .save.conflict,
  .save.error {
    color: #fca5a5;
  }
  .save.dirty,
  .save.saving {
    color: #fde68a;
  }
  .actions {
    display: flex;
    gap: 6px;
  }
  .actions button {
    background: rgba(255, 255, 255, 0.1);
    color: #fff;
    border-color: transparent;
  }
  .actions button:hover:not(:disabled) {
    background: rgba(255, 255, 255, 0.2);
  }
  .actions button:disabled {
    opacity: 0.35;
  }
  .spacer {
    flex: 1;
  }
  .lang {
    background: #26324a;
    color: #fff;
    border-color: transparent;
    border-radius: 7px;
    min-height: 34px;
  }
  .user {
    background: rgba(255, 255, 255, 0.1);
    color: #fff;
    border-color: transparent;
    white-space: nowrap;
  }
  /* tablets and phones: use a second row instead of running off the screen */
  @media (max-width: 1000px) {
    .topbar {
      flex-wrap: wrap;
      row-gap: 6px;
    }
  }
</style>
