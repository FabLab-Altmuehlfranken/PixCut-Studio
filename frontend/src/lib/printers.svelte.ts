// The printers and their state, polled while a page that shows them is open.
import { api } from "./api";
import type { Printer } from "./types";

class Printers {
  list = $state<Printer[]>([]);
  error = $state("");
  loaded = $state(false);

  async load() {
    try {
      const r = await api.printers();
      this.list = r.printers;
      this.error = r.error;
      this.loaded = true;
    } catch {
      this.loaded = false; // server not reachable: say nothing rather than something old
    }
  }

  /** Keep up to date; returns the function that stops it (for $effect). */
  poll(): () => void {
    let stop = false;
    const tick = async () => {
      await this.load();
      if (!stop) setTimeout(tick, 4000);
    };
    void tick();
    return () => {
      stop = true;
    };
  }
}
export const printers = new Printers();
