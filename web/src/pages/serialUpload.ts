import { get } from "../api/client";
import { terminalJobStatuses } from "../components/useBatchJobs";

function delay(signal: AbortSignal) {
  return new Promise<void>(resolve => {
    const finish = () => {
      window.clearTimeout(timer);
      signal.removeEventListener("abort", finish);
      resolve();
    };
    const timer = window.setTimeout(finish, 3000);
    signal.addEventListener("abort", finish, {once: true});
  });
}

// Wait before creating the next server job. Aborting this read never cancels an accepted job.
export async function waitForUploadSlot(id: string, signal: AbortSignal) {
  const deadline = Date.now() + 20 * 60 * 1000;
  while (!signal.aborted && Date.now() < deadline) {
    const {data} = await get<{job_id: string; status: string}>(`/api/v1/jobs/${encodeURIComponent(id)}`, signal);
    if (signal.aborted || data.job_id !== id) return false;
    if (terminalJobStatuses.has(data.status)) return true;
    await delay(signal);
  }
  return false;
}
