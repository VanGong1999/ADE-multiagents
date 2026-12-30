import type { JobSummary } from "../api/types";
import { hasKey, useI18n } from "../i18n";
import { href } from "../router";

export function BatchProgress({ job }: { job: JobSummary }) {
  const { t } = useI18n();
  const progress = job.progress;
  const current=job.current_result;
  const parts=job.record_summary;
  const turns=job.orientation_summary;
  if (!progress?.total) return <span>—</span>;
  const statuses = job.status === "failed" || job.status === "partial"
    ? (["failed", "partial"] as const) : (["running", "ready", "blocked"] as const);
  const state = job.status === "cancelled" ? undefined : statuses.find(key => progress.stages[key]?.length);
  const labels = state ? progress.stages[state]?.map(stage => {
    const key = `flow.${stage}`;
    return hasKey(key) ? t(key) : stage;
  }) : [];
  const count = t("batchProgress.count", {done: progress.finished, total: progress.total});
  return <div className="batch-progress">
    <a href={href({name: "workbench", jobId: job.job_id, tab: "timeline"})}>{count}</a>
    <progress aria-label={count} value={progress.finished} max={progress.total}/>
    {job.language_summary && <a className="language-summary" href={href({name:"workbench",jobId:job.job_id,tab:"timeline"})}>
      {(["chi_sim","eng","chi_sim+eng","eng+chi_sim"] as const).map(l=>job.language_summary?.[l]?<span key={l}>{t(`script.${l}`)} × {job.language_summary[l]}</span>:null)}
    </a>}
    {job.deskew_summary && <a className="deskew-link orientation-link" href={href({name:"workbench",jobId:job.job_id})}>
      {t("scan.summary",{n:job.deskew_summary.corrected,total:job.deskew_summary.checked})}
      {job.deskew_summary.recovered!=null&&" · "+t("scanRecovery.summary",{n:job.deskew_summary.recovered})} ↗
    </a>}
    {turns && <a className="orientation-link" data-warn={!!turns.unresolved}
      href={href({name:"workbench",jobId:job.job_id})}>
      {t("direction.summary",{n:turns.corrected,total:turns.checked})}
      {!!turns.unresolved && <span>{t("direction.held",{n:turns.unresolved})}</span>}
    </a>}
    {parts&&<a className="record-link" href={href({name:"workbench",jobId:job.job_id})}>
      {t("record.row",{revision:job.result_revision??"—",n:parts.records,fields:parts.fields})}
      {parts.skipped>0&&<b>{t("split.pending",{n:parts.skipped})}</b>}
    </a>}
    {current&&current.job_id!==job.job_id&&<a className="current-link" href={href({name:"workbench",jobId:current.job_id})}>
      {t("record.current",{n:current.revision})} ↗
    </a>}
    {state && <small>{t(`batchProgress.${state}`)} · {labels?.join(" · ")}</small>}
  </div>;
}

export function BatchReviewLinks({ job }: { job: JobSummary }) {
  const { t } = useI18n();
  const amounts = job.amount_review;
  if (!job.pending_reviews && !amounts?.closed) return null;
  return <div className="batch-review-links">
    {!!job.pending_reviews && <a className="meta" href={href({name:"workbench", jobId:job.job_id, tab:"reviews"})}>
      {t("upload.reviewCount", {n:job.pending_reviews})}
    </a>}
    {amounts && (amounts.pending > 0 || amounts.closed > 0) &&
      <a className="amount-flag" data-state={amounts.pending ? amounts.pending > amounts.second ? "open" : "second" : "closed"}
        href={href({name:"workbench", jobId:job.job_id, tab:"amounts"})}>
        {amounts.pending > amounts.second && <span>{t("amounts.open", {n:amounts.pending-amounts.second})}</span>}
        {amounts.second > 0 && <span>{t("amounts.second", {n:amounts.second})}</span>}
        {!amounts.pending && <span>{t("amounts.closed",{n:amounts.closed})}</span>}
      </a>}
    {!!job.pending_ocr_pages && <a href={href({name:"workbench", jobId:job.job_id, tab:"conflicts"})}>
      {t("ade.pendingPages", {n:job.pending_ocr_pages})}
    </a>}
  </div>;
}

export function StopGuidance({job, inspect}: {
  job: Pick<JobSummary,"status"|"stop_reason"|"stop_detail"|"error_code">;
  inspect?:()=>void;
}) {
  const {t} = useI18n();
  if (!["failed","partial","cancelled"].includes(job.status)) return null;
  const detail=job.stop_detail;
  if (detail && job.status==="failed") {
    const message=`stopDetail.${detail.category}`;
    const label=`ade.${detail.stage}`;
    if (hasKey(message) && hasKey(label)) return <small className="stop-guidance verified-stop">
      <strong>{t(label)} · {t("workbench.attempt")} {detail.attempt}</strong>
      <span>{t(message)}</span>
      {inspect && <button className="link" type="button" onClick={inspect}>{t("stopDetail.open")}</button>}
    </small>;
  }
  if (job.error_code === "ENGINE_MEMORY_LIMIT") {
    return <small className="stop-guidance">{t("stop.ocrMemory")}</small>;
  }
  const inputKey = `inputError.${job.error_code?.split(":", 1)[0]}`;
  if (job.status === "failed" && !job.stop_reason && hasKey(inputKey)) {
    return <small className="stop-guidance">{t(inputKey)}</small>;
  }
  const key = `stop.${job.stop_reason ?? job.status}`;
  return <small className="stop-guidance">{hasKey(key) ? t(key) : t("stop.failed")}</small>;
}
