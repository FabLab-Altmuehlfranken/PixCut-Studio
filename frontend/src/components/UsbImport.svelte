<script lang="ts">
  import { api } from "../lib/api";
  import { studio } from "../lib/state.svelte";
  import Modal from "./Modal.svelte";

  type Entry = { name: string; path: string; dir?: boolean; size?: number };
  let path = $state<string | null>(null);
  let entries = $state<Entry[]>([]);
  let picked = $state<Set<string>>(new Set());
  let stack = $state<string[]>([]);
  let folder = $state(studio.folder ?? "");
  let loading = $state(false);

  async function open(p: string | null) {
    loading = true;
    try {
      const r = await api.removable(p ?? undefined);
      path = r.path;
      entries = r.entries;
      picked = new Set();
    } catch (e) {
      studio.error(e);
    } finally {
      loading = false;
    }
  }
  void open(null);

  function enter(e: Entry) {
    stack = [...stack, path ?? ""];
    void open(e.path);
  }

  function back() {
    const prev = stack[stack.length - 1];
    stack = stack.slice(0, -1);
    void open(prev || null);
  }

  function toggle(p: string) {
    const s = new Set(picked);
    s.has(p) ? s.delete(p) : s.add(p);
    picked = s;
  }

  const files = $derived(entries.filter((e) => !e.dir));

  async function doImport() {
    studio.busy = "Importing…";
    try {
      const res = await api.importRemovable([...picked], folder, studio.user);
      const bad = res.filter((r) => !r.ok);
      bad.forEach((r) => studio.toast(`${r.file}: ${r.error}`, "error"));
      studio.toast(`Imported ${res.length - bad.length} image(s).`, "ok");
      await studio.loadLibrary();
      studio.dialog = null;
    } catch (e) {
      studio.error(e);
    } finally {
      studio.busy = null;
    }
  }
</script>

<Modal title="Import from USB stick" wide onclose={() => (studio.dialog = null)}>
  <div class="row between">
    <div class="row">
      {#if path}<button class="small" onclick={back}>← Back</button>{/if}
      <span class="muted">{path ?? "Plugged-in drives"}</span>
    </div>
    <div class="row">
      {#if files.length}
        <button class="small ghost" onclick={() => (picked = new Set(files.map((f) => f.path)))}>Select all images</button>
      {/if}
      <button class="small ghost" onclick={() => open(path)}>Refresh</button>
    </div>
  </div>
  <div class="browser">
    {#if loading}
      <p class="muted">Loading…</p>
    {:else if !entries.length}
      <p class="muted">{path ? "No images in this folder." : "No USB stick found. Plug one in and press Refresh."}</p>
    {/if}
    {#each entries as e (e.path)}
      {#if e.dir || !path}
        <button class="entry dir" onclick={() => enter(e)}>📁 {e.name}</button>
      {:else}
        <label class="entry" class:on={picked.has(e.path)}>
          <input type="checkbox" checked={picked.has(e.path)} onchange={() => toggle(e.path)} />
          🖼 {e.name} <span class="muted">{((e.size ?? 0) / 1024).toFixed(0)} KB</span>
        </label>
      {/if}
    {/each}
  </div>
  {#snippet footer()}
    <label class="row">Into folder <input bind:value={folder} placeholder="(top level)" /></label>
    <span class="spacer"></span>
    <button onclick={() => (studio.dialog = null)}>Cancel</button>
    <button class="primary" disabled={!picked.size || !!studio.busy} onclick={doImport}>Import {picked.size || ""}</button>
  {/snippet}
</Modal>

<style>
  .between {
    justify-content: space-between;
    margin-bottom: 8px;
  }
  .browser {
    display: flex;
    flex-direction: column;
    gap: 2px;
    max-height: 55vh;
    overflow-y: auto;
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 6px;
  }
  .entry {
    display: flex;
    gap: 8px;
    align-items: center;
    padding: 7px 10px;
    border-radius: 6px;
    text-align: left;
    background: none;
    border: none;
    cursor: pointer;
  }
  .entry:hover {
    background: var(--hover);
  }
  .entry.on {
    background: var(--accent-soft);
  }
  .spacer {
    flex: 1;
  }
</style>
