import { serverText, t, type Msg } from "./i18n.svelte";
import type { Job } from "./types";

export const STATUS_LABEL: Record<Job["status"], Msg> = {
  pending: "Waiting for approval",
  queued: "Approved, waiting",
  printing: "Printing",
  done: "Done",
  failed: "Failed",
  rejected: "Rejected",
  cancelled: "Cancelled",
};

/** The job's message in the chosen language. A rejection reason was typed by
 * staff and is shown as written, except for the two standard ones. */
export function jobMessage(j: Job): string {
  const standard = j.message === "Rejected by staff" || j.message === "Withdrawn by staff";
  return j.status === "rejected" && !standard ? j.message : serverText(j.message);
}
