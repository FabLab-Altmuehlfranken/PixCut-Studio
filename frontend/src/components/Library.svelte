<script lang="ts">
  import { api, thumbUrl } from "../lib/api";
  import { serverText, t, tn } from "../lib/i18n.svelte";
  import { studio } from "../lib/state.svelte";
  import type { Asset } from "../lib/types";

  let fileInput: HTMLInputElement | undefined = $state();
  let menuFor = $state<string | null>(null);
  let dropFolder = $state<string | null>(null);

  const visible = $derived(
    studio.assets.filter((a) => {
      if (studio.folder !== null && a.folder !== studio.folder) return false;
      if (studio.search && !a.name.toLowerCase().includes(studio.search.toLowerCase())) return false;
      return true;
    }),
  );

  const tree = $derived(
    studio.folders.map((f) => ({ ...f, depth: f.path.split("/").length - 1, label: f.path.split("/").pop()! })),
  );
  const rootCount = $derived(studio.assets.filter((a) => a.folder === "").length);

  async function upload(files: File[]) {
    if (!files.length) return;
    studio.busy = tn(files.length, "Uploading {n} file…", "Uploading {n} files…");
    try {
      const res = await api.upload(files, studio.folder ?? "", studio.user);
      const bad = res.filter((r) => !r.ok);
      for (const r of bad) studio.toast(`${r.file}: ${serverText(r.error)}`, "error", 8000);
      const ok = res.filter((r) => r.ok).length;
      if (ok) studio.toast(tn(ok, "Uploaded {n} image.", "Uploaded {n} images."), "ok");
      await studio.loadLibrary();
    } catch (e) {
      studio.error(e);
    } finally {
      studio.busy = null;
      if (fileInput) fileInput.value = "";
    }
  }

  async function newFolder() {
    const base = studio.folder ? `${studio.folder}/` : "";
    const name = prompt(t("New folder name"), "");
    if (!name) return;
    try {
      await api.createFolder(base + name);
      await studio.loadLibrary();
      studio.folder = base + name;
    } catch (e) {
      studio.error(e);
    }
  }

  async function renameFolder(path: string) {
    const name = prompt(t("Rename folder"), path);
    if (!name || name === path) return;
    try {
      await api.renameFolder(path, name);
      if (studio.folder === path) studio.folder = name;
      await studio.loadLibrary();
    } catch (e) {
      studio.error(e);
    }
  }

  async function deleteFolder(path: string) {
    if (!confirm(t("Delete the empty folder “{name}”?", { name: path }))) return;
    try {
      await api.deleteFolder(path);
      if (studio.folder === path) studio.folder = null;
      await studio.loadLibrary();
    } catch (e) {
      studio.error(e);
    }
  }

  async function rename(a: Asset) {
    menuFor = null;
    const name = prompt(t("Rename image"), a.name);
    if (!name || name === a.name) return;
    try {
      await api.patchAsset(a.id, { name });
      await studio.loadLibrary();
    } catch (e) {
      studio.error(e);
    }
  }

  async function move(a: Asset, folder: string) {
    try {
      await api.patchAsset(a.id, { folder });
      await studio.loadLibrary();
    } catch (e) {
      studio.error(e);
    }
  }

  async function moveTo(a: Asset) {
    menuFor = null;
    const folder = prompt(t("Move to folder (empty = top level)"), a.folder);
    if (folder === null) return;
    await move(a, folder);
  }

  async function duplicate(a: Asset) {
    menuFor = null;
    try {
      await api.duplicateAsset(a.id, studio.user, t("copy"));
      await studio.loadLibrary();
    } catch (e) {
      studio.error(e);
    }
  }

  async function setPublic(a: Asset, pub: boolean) {
    menuFor = null;
    try {
      await api.patchAsset(a.id, { public: pub });
      await studio.loadLibrary();
      studio.toast(t(pub ? "“{name}” is now visible to everyone." : "“{name}” is now private.", { name: a.name }), "ok");
    } catch (e) {
      studio.error(e);
    }
  }

  async function remove(a: Asset) {
    menuFor = null;
    const used = await api.assetUsage(a.id);
    const onSheet = studio.sheet.placements.some((p) => p.asset_id === a.id);
    let msg = t("Delete “{name}”?", { name: a.name });
    if (used.length) {
      const names = used.map((d) => d.name).join(", ");
      msg += "\n\n";
      msg += tn(
        used.length,
        "It is used in {n} draft: {names}. Those stickers will disappear.",
        "It is used in {n} drafts: {names}. Those stickers will disappear.",
        { names },
      );
    }
    if (!confirm(msg)) return;
    try {
      await api.deleteAsset(a.id, true);
      if (onSheet) studio.mutate((s) => (s.placements = s.placements.filter((p) => p.asset_id !== a.id)));
      await studio.loadLibrary();
    } catch (e) {
      studio.error(e);
    }
  }

  function onDragStart(ev: DragEvent, a: Asset) {
    ev.dataTransfer?.setData("application/x-pixcut-studio-asset", a.id);
    ev.dataTransfer!.effectAllowed = "copyMove";
  }

  function onFolderDrop(ev: DragEvent, folder: string) {
    ev.preventDefault();
    dropFolder = null;
    const id = ev.dataTransfer?.getData("application/x-pixcut-studio-asset");
    const a = id ? studio.assetsById.get(id) : null;
    if (a && a.folder !== folder) void move(a, folder);
  }

  function folderDragOver(ev: DragEvent, folder: string) {
    if (ev.dataTransfer?.types.includes("application/x-pixcut-studio-asset")) {
      ev.preventDefault();
      dropFolder = folder;
    }
  }
</script>

<svelte:window onclick={() => (menuFor = null)} />

<aside class="library panel">
  <header>
    <h2>{t("Library")}</h2>
    <div class="row">
      <button class="primary small" onclick={() => fileInput?.click()} title={t("Upload images (PNG, JPEG, WebP, SVG…)")}>{t("Upload")}</button>
      {#if studio.info?.kiosk}
        <button class="small" onclick={() => (studio.dialog = "usb")} title={t("Import from a USB stick")}>USB</button>
      {/if}
      <input
        bind:this={fileInput}
        type="file"
        multiple
        accept="image/*,.svg"
        hidden
        onchange={(e) => upload([...((e.currentTarget as HTMLInputElement).files ?? [])])}
      />
    </div>
  </header>
  {#if studio.info && !studio.info.uploads_public}
    <p class="privacy muted">🔒 {t("Your uploads are private to this browser.")}</p>
  {:else if studio.info && !studio.info.kiosk}
    <p class="privacy muted">{t("Your uploads are visible to everyone.")}</p>
  {/if}

  <nav class="folders">
    <button class="folder" class:active={studio.folder === null} onclick={() => (studio.folder = null)}>
      {t("All images")} <span class="count">{studio.assets.length}</span>
    </button>
    <button
      class="folder"
      class:active={studio.folder === ""}
      class:drop={dropFolder === ""}
      onclick={() => (studio.folder = "")}
      ondragover={(e) => folderDragOver(e, "")}
      ondragleave={() => (dropFolder = null)}
      ondrop={(e) => onFolderDrop(e, "")}
    >
      {t("Unsorted")} <span class="count">{rootCount}</span>
    </button>
    {#each tree as f (f.path)}
      <div class="folder-row" style="padding-left: {f.depth * 14}px">
        <button
          class="folder"
          class:active={studio.folder === f.path}
          class:drop={dropFolder === f.path}
          onclick={() => (studio.folder = f.path)}
          ondragover={(e) => folderDragOver(e, f.path)}
          ondragleave={() => (dropFolder = null)}
          ondrop={(e) => onFolderDrop(e, f.path)}
          title={f.path}
        >
          📁 {f.label} <span class="count">{f.count}</span>
        </button>
        <span class="folder-actions">
          <button class="icon tiny" title={t("Rename folder")} onclick={() => renameFolder(f.path)}>✎</button>
          {#if f.count === 0}
            <button class="icon tiny" title={t("Delete folder")} onclick={() => deleteFolder(f.path)}>×</button>
          {/if}
        </span>
      </div>
    {/each}
    <button class="ghost small new-folder" onclick={newFolder}>+ {t("New folder")}</button>
  </nav>

  <div class="search">
    <input type="search" placeholder={t("Search images…")} bind:value={studio.search} />
  </div>

  <div class="grid">
    {#each visible as a (a.id)}
      <div class="tile" draggable="true" ondragstart={(e) => onDragStart(e, a)} role="listitem">
        <button class="thumb" onclick={() => studio.addAssetAuto(a)} title={t("Add “{name}” to the sheet", { name: a.name })}>
          <img src={thumbUrl(a)} alt={a.name} loading="lazy" />
          {#if a.kind === "svg"}<span class="badge">SVG</span>{/if}
          {#if a.file_cut}<span class="badge cutb" title={t("Has its own cutline")}>✂</span>{/if}
          {#if !a.public}
            <span class="badge priv" title={t(!a.mine ? "Private image of a visitor's browser" : "Private: only this browser can see it")}>🔒</span>
          {/if}
        </button>
        <div class="meta">
          <span class="name" title={a.name}>{a.name}</span>
          <button class="icon tiny" title={t(a.editable ? "Image settings: background and cutline" : "Shared image: make your own copy to change it")} onclick={() => studio.editAsset(a)}>⚙</button>
          <button
            class="icon tiny"
            title={t("More")}
            onclick={(e) => {
              e.stopPropagation();
              menuFor = menuFor === a.id ? null : a.id;
            }}>⋯</button
          >
        </div>
        {#if menuFor === a.id}
          <div class="menu" role="menu">
            <button onclick={() => studio.addAssetAuto(a)}>{t("Add to sheet")}</button>
            {#if a.editable}
              <button onclick={() => studio.editAsset(a)}>{t("Edit background / cutline…")}</button>
              <button onclick={() => rename(a)}>{t("Rename…")}</button>
              <button onclick={() => moveTo(a)}>{t("Move to folder…")}</button>
            {:else}
              <button onclick={() => studio.editAsset(a)}>{t("Make my own copy to edit…")}</button>
            {/if}
            <button onclick={() => duplicate(a)}>{t("Duplicate")}</button>
            {#if studio.info?.kiosk}
              <button onclick={() => setPublic(a, !a.public)}>{t(a.public ? "Make private" : "Share with everyone")}</button>
            {/if}
            <a href="/api/assets/{a.id}/original" download>{t("Download original")}</a>
            {#if a.editable}<button class="danger" onclick={() => remove(a)}>{t("Delete…")}</button>{/if}
          </div>
        {/if}
      </div>
    {:else}
      <p class="muted empty">
        {t(studio.search ? "No matching images." : "No images here yet. Upload some, or drop files onto the sheet.")}
      </p>
    {/each}
  </div>
</aside>

<style>
  .library {
    width: 290px;
    display: flex;
    flex-direction: column;
    min-height: 0;
    border-right: 1px solid var(--border);
  }
  header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 10px 12px;
  }
  h2 {
    margin: 0;
    font-size: 15px;
  }
  .folders {
    display: flex;
    flex-direction: column;
    padding: 0 8px 6px;
    max-height: 34%;
    overflow-y: auto;
    border-bottom: 1px solid var(--border);
  }
  .folder-row {
    display: flex;
    align-items: center;
  }
  .folder-row .folder {
    flex: 1;
    min-width: 0;
  }
  .folder-actions {
    display: none;
  }
  .folder-row:hover .folder-actions {
    display: flex;
  }
  .folder {
    text-align: left;
    background: none;
    border: 1px solid transparent;
    padding: 5px 8px;
    border-radius: 6px;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
    display: flex;
    justify-content: space-between;
    gap: 6px;
  }
  .folder:hover {
    background: var(--hover);
  }
  .folder.active {
    background: var(--accent-soft);
    color: var(--accent-strong);
    font-weight: 600;
  }
  .folder.drop {
    border-color: var(--accent);
    border-style: dashed;
  }
  .count {
    color: var(--muted);
    font-weight: normal;
    font-size: 12px;
  }
  .new-folder {
    align-self: flex-start;
    margin-top: 2px;
  }
  .search {
    padding: 8px 10px;
  }
  .search input {
    width: 100%;
  }
  .grid {
    flex: 1;
    overflow-y: auto;
    padding: 4px 10px 12px;
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(118px, 1fr));
    gap: 10px;
    align-content: start;
  }
  .tile {
    position: relative;
    border: 1px solid var(--border);
    border-radius: 8px;
    background: var(--panel);
    overflow: visible;
  }
  .thumb {
    display: block;
    width: 100%;
    aspect-ratio: 1;
    padding: 6px;
    border: none;
    border-radius: 8px 8px 0 0;
    background: var(--checker);
    cursor: pointer;
    position: relative;
  }
  .thumb img {
    width: 100%;
    height: 100%;
    object-fit: contain;
  }
  .thumb:hover {
    outline: 2px solid var(--accent);
  }
  .badge {
    position: absolute;
    top: 4px;
    left: 4px;
    font-size: 10px;
    background: #1e293b;
    color: #fff;
    border-radius: 4px;
    padding: 1px 4px;
  }
  .badge.priv {
    top: auto;
    bottom: 4px;
    background: rgba(30, 41, 59, 0.75);
  }
  .badge.cutb {
    left: auto;
    right: 4px;
    background: #e11d48;
  }
  .meta {
    display: flex;
    align-items: center;
    gap: 2px;
    padding: 3px 4px 4px 8px;
  }
  .name {
    flex: 1;
    min-width: 0;
    font-size: 12px;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .privacy {
    margin: -4px 12px 6px;
    font-size: 11.5px;
  }
  .menu {
    position: absolute;
    z-index: 20;
    right: 0;
    top: 100%;
    min-width: 190px;
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 8px;
    box-shadow: var(--shadow);
    display: flex;
    flex-direction: column;
    padding: 4px;
  }
  .menu button,
  .menu a {
    text-align: left;
    background: none;
    border: none;
    padding: 7px 10px;
    border-radius: 5px;
    color: inherit;
    text-decoration: none;
    font-size: 13px;
  }
  .menu button:hover,
  .menu a:hover {
    background: var(--hover);
  }
  .menu .danger {
    color: var(--danger);
  }
  .empty {
    grid-column: 1 / -1;
    text-align: center;
    padding: 20px 8px;
  }
</style>
