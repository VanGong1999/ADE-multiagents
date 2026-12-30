import { useEffect, useState } from "react";

import { useSession } from "../session";
import { get } from "../api/client";
import type { JobList, JobSummary } from "../api/types";

export const terminalJobStatuses = new Set(["succeeded", "partial", "failed", "cancelled"]);

// In batch mode the server returns the latest run for each document. A new
// job id is valid, but an omitted document must never look like a running job.
export function reconcileJobs(params: URLSearchParams, jobs: JobSummary[]) {
  const batchId = params.get("batch_id");
  const expected = new Set(params.getAll(batchId ? "document_id" : "job_id"));
  const byId = new Map<string, JobSummary>();
  for (const job of jobs) {
    if (!job.job_id || byId.has(job.job_id) || (batchId && job.batch_id !== batchId) ||
        !expected.delete(batchId ? job.document_id : job.job_id)) {
      throw new Error("INVALID_BATCH_RESULT");
    }
    byId.set(job.job_id, job);
  }
  return { jobs: Object.fromEntries(byId), missing: expected };
}

/** Refresh one workspace-scoped list for the visible batch, stopping when all its jobs finish. */
export function useBatchJobs(rows: {job:string|null;documentId?:string;batchId?:string}[], visible: boolean) {
  const ids = rows.flatMap(row=>row.job?[row.job]:[]);
  const documents = rows.flatMap(row=>row.documentId?[row.documentId]:[]);
  const batchId = rows.find(row=>row.batchId)?.batchId;
  const signature = ids.join(",");
  const [verified,setVerified] = useState(false);
  const [snapshot,setSnapshot] = useState("");
  const [missing,setMissing] = useState(new Set<string>());
  const [jobs, setJobs] = useState<Record<string, JobSummary>>({});
  const [error, setError] = useState<unknown>(null);
  const [retry, setRetry] = useState(0);
  const { can } = useSession();
  const params = new URLSearchParams();
  if (batchId && documents.length === ids.length) {
    params.set("batch_id",batchId);
    documents.forEach(id=>params.append("document_id",id));
  } else ids.forEach(id=>params.append("job_id",id));
  params.set("include_progress", "true");
  if (can("trace:read")) params.set("include_steps", "true");
  if (can("reviews:read")) params.set("include_review_counts", "true");
  const query = ids.length ? params.toString() : "";
  const key = JSON.stringify([query, signature, retry]);
  useEffect(() => {
    setVerified(false);
    if (!query || !visible) {
      setError(null);
      return;
    }
    setError(null);
    const ctl = new AbortController();
    let timer: number | undefined;
    const refresh = async () => {
      try {
        const response = await get<JobList>(`/api/v1/jobs?${query}`, ctl.signal);
        if (ctl.signal.aborted) return;
        const batch = response.data.jobs;
        const next = reconcileJobs(new URLSearchParams(query), batch);
        setVerified(true);
        setSnapshot(key);
        setJobs(next.jobs);
        setMissing(next.missing);
        setError(null);
        if (batch.some(job => !terminalJobStatuses.has(job.status))) timer = window.setTimeout(refresh, 2000);
      } catch (err) {
        if (!ctl.signal.aborted) { setSnapshot(""); setError(err); }
      }
    };
    void refresh();
    return () => { ctl.abort(); window.clearTimeout(timer); };
  }, [query, key, visible]);
  const matchesQueue = snapshot === key && !!query;
  const unavailable = new Set(rows.flatMap(row => {
    const id = params.has("batch_id") ? row.documentId : row.job;
    return matchesQueue && row.job && id && missing.has(id) ? [row.job] : [];
  }));
  const current = matchesQueue && visible && verified;
  return {
    jobs: current ? jobs : {},
    preview: matchesQueue ? jobs : null,
    unavailable: current ? unavailable : new Set<string>(),
    current, error: query ? error : null, reload: () => setRetry(n => n + 1),
  };
}
