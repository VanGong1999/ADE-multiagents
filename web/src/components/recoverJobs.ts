import { ApiError, hasToken, post, sessionGeneration } from "../api/client";
import type { JobSummary } from "../api/types";

type Issue = "changed" | "rejected" | "denied" | "limited" | "unknown";
export type RecoveryRow = {
  job: JobSummary;
  state: Issue | "waiting" | "sending" | "accepted" | "replayed" | "paused";
  child?: string;
  error?: unknown;
};

export const resumable = ({state}: RecoveryRow) =>
  state === "paused" || state === "unknown" || state === "limited";

export function recoveryIssue(error: unknown): Issue {
  if (!(error instanceof ApiError) || error.status >= 500 || error.status === 408) return "unknown";
  if (error.status === 401 || error.status === 403) return "denied";
  if (error.status === 429) return "limited";
  if (error.status === 409 && error.code === "BATCH_CHANGED") return "changed";
  return "rejected";
}

interface Receipt {
  job_id: string;
  rerun_of: string;
  batch_id: string;
  document_id: string;
  replayed: boolean;
}

export const recoverable = (job: JobSummary) =>
  ["failed", "partial", "cancelled"].includes(job.status);

export const recoveryKey = (id: string) => "batch-recover-v2-" + id;

async function submit(job: JobSummary, batch: string, signal: AbortSignal): Promise<RecoveryRow> {
  if (job.batch_id !== batch || !batch || !recoverable(job)) {
    throw new ApiError(409, "BATCH_CHANGED", "Refresh the batch");
  }
  const {data} = await post<Receipt>("/api/v1/jobs/" + encodeURIComponent(job.job_id) + "/rerun",
    {recovery_batch: batch}, {signal, idempotencyKey: recoveryKey(job.job_id)});
  if (!data || data.rerun_of !== job.job_id || data.document_id !== job.document_id ||
      data.batch_id !== batch || typeof data.replayed !== "boolean" ||
      typeof data.job_id !== "string" || !/^job_[a-zA-Z0-9_-]+$/.test(data.job_id) || data.job_id === job.job_id) {
    throw new Error("INVALID_RECOVERY_RECEIPT");
  }
  return {job, state: data.replayed ? "replayed" : "accepted", child: data.job_id};
}

/** Submit a confirmed snapshot in order. A stop lets the current receipt settle. */
export async function recoverJobs(
  jobs: JobSummary[], batch: string, signal: AbortSignal, stop: () => boolean,
  update: (row: RecoveryRow) => void,
) {
  const session = sessionGeneration();
  const current = () => !signal.aborted && sessionGeneration() === session && hasToken();
  let paused = false;
  for (const job of jobs) {
    if (!current()) return;
    if (paused || stop()) {
      paused = true;
      update({job, state: "paused"});
      continue;
    }
    update({job, state: "sending"});
    let row: RecoveryRow;
    const request = new AbortController();
    const abort = () => request.abort();
    signal.addEventListener("abort", abort, {once:true});
    // Bound the HTTP acknowledgement, independent of OCR execution time.
    const timer = setTimeout(abort, 30_000);
    try {
      row = await submit(job, batch, request.signal);
    } catch (error) {
      const state = recoveryIssue(error);
      row = {job, state, error};
      paused = state !== "changed" && state !== "rejected";
    } finally {
      clearTimeout(timer);
      signal.removeEventListener("abort", abort);
    }
    if (!current()) return;
    update(row);
  }
}
