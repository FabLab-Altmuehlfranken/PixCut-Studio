import type { Job } from "./types";

export const STATUS_LABEL: Record<Job["status"], string> = {
  pending: "Waiting for approval",
  queued: "Approved, waiting",
  printing: "Printing",
  done: "Done",
  failed: "Failed",
  rejected: "Rejected",
  cancelled: "Cancelled",
};
