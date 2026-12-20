<script lang="ts">
  import { studio } from "./lib/state.svelte";
  import AssetEditor from "./components/AssetEditor.svelte";
  import Dialogs from "./components/Dialogs.svelte";
  import Inspector from "./components/Inspector.svelte";
  import Library from "./components/Library.svelte";
  import QueueView from "./components/QueueView.svelte";
  import SheetCanvas from "./components/SheetCanvas.svelte";
  import StaffView from "./components/StaffView.svelte";
  import TopBar from "./components/TopBar.svelte";
  import UsbImport from "./components/UsbImport.svelte";

  let ready = $state(false);
  let failed = $state<string | null>(null);

  studio
    .init()
    .then(() => (ready = true))
    .catch((e) => (failed = String(e)));

  // A job of mine changed state: tell me.
  let lastStates = new Map<string, string>();
  $effect(() => {
    for (const j of studio.jobs.filter((j) => j.mine)) {
      const prev = lastStates.get(j.id);
      if (prev && prev !== j.status) {
        if (j.status === "done") studio.toast(`“${j.name}” has been printed. Pick it up at the printer!`, "ok", 10000);
        else if (j.status === "rejected") studio.toast(`“${j.name}” was rejected: ${j.message}`, "error", 12000);
        else if (j.status === "failed") studio.toast(`“${j.name}” failed: ${j.message}`, "error", 12000);
        else if (j.status === "queued") studio.toast(`“${j.name}” was approved and will print soon.`, "info", 6000);
      }
      lastStates.set(j.id, j.status);
    }
  });
</script>

{#if failed}
  <div class="fatal">
    <h1>Cannot reach the PixCut server</h1>
    <p>{failed}</p>
    <button onclick={() => location.reload()}>Retry</button>
  </div>
{:else if !ready}
  <div class="fatal"><p class="muted">Loading…</p></div>
{:else}
  <div class="app">
    <TopBar />
    {#if studio.view === "editor"}
      <main class="editor">
        <Library />
        <SheetCanvas />
        <Inspector />
      </main>
    {:else if studio.view === "queue"}
      <main class="page-wrap"><QueueView /></main>
    {:else}
      <main class="page-wrap"><StaffView /></main>
    {/if}
  </div>

  {#if studio.editAssetId}
    {#key studio.editAssetId}<AssetEditor assetId={studio.editAssetId} />{/key}
  {/if}
  {#if studio.dialog === "usb"}<UsbImport />{/if}
  <Dialogs />

  {#if studio.busy}
    <div class="busy"><div class="spinner"></div>{studio.busy}</div>
  {/if}
  <div class="toasts" aria-live="polite">
    {#each studio.toasts as t (t.id)}
      <div class="toast {t.kind}">{t.text}</div>
    {/each}
  </div>
{/if}

<style>
  .app {
    height: 100vh;
    display: flex;
    flex-direction: column;
  }
  .editor {
    flex: 1;
    display: flex;
    min-height: 0;
  }
  .page-wrap {
    flex: 1;
    display: flex;
    min-height: 0;
  }
  .fatal {
    height: 100vh;
    display: grid;
    place-content: center;
    text-align: center;
    gap: 8px;
  }
  .busy {
    position: fixed;
    left: 50%;
    top: 64px;
    transform: translateX(-50%);
    background: #0f172a;
    color: #fff;
    padding: 10px 18px;
    border-radius: 999px;
    display: flex;
    gap: 10px;
    align-items: center;
    z-index: 300;
    box-shadow: var(--shadow);
  }
  .spinner {
    width: 16px;
    height: 16px;
    border: 2px solid rgba(255, 255, 255, 0.3);
    border-top-color: #fff;
    border-radius: 50%;
    animation: spin 0.8s linear infinite;
  }
  @keyframes spin {
    to {
      transform: rotate(360deg);
    }
  }
  .toasts {
    position: fixed;
    right: 16px;
    bottom: 16px;
    display: flex;
    flex-direction: column;
    gap: 8px;
    z-index: 400;
    max-width: 420px;
  }
  .toast {
    padding: 10px 14px;
    border-radius: 8px;
    background: #1e293b;
    color: #fff;
    box-shadow: var(--shadow);
    font-size: 14px;
  }
  .toast.error {
    background: #b91c1c;
  }
  .toast.ok {
    background: #15803d;
  }
</style>
