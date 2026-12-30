import { defineConfig } from "vite";
import { svelte } from "@sveltejs/vite-plugin-svelte";

// The production build is written into the Python package, so the kiosk
// needs no Node.js at runtime.
export default defineConfig({
  plugins: [svelte()],
  build: {
    outDir: "../src/pixcut_studio/server/static",
    emptyOutDir: true,
  },
  server: {
    proxy: { "/api": "http://127.0.0.1:8000" },
  },
});
