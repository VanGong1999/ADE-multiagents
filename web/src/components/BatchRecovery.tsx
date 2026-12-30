import { useState } from "react";
import { ApiError } from "../api/client";
import { recoverable, resumable, type RecoveryRow } from "./recoverJobs";
import type { JobSummary } from "../api/types";
import { useI18n } from "../i18n";
import { StopGuidance } from "./BatchProgress";
import { Confirm, Status } from "./common";
import { href } from "../router";

export function recoveryReason(status?: string) {
  switch (status) {
    case "failed": return "status.failed";
    case "partial": return "status.partial";
    case "cancelled": return "status.cancelled";
    default: return null;
  }
}

type GuidanceJob = Pick<JobSummary, "status" | "job_id" | "error_code" | "result_revision" |
  "template_result" | "current_result" | "record_summary" | "stop_reason">;

export function nextBatchAction(job: GuidanceJob) {
  if (job.status !== "partial" || job.result_revision == null || job.error_code || job.stop_reason ||
      job.record_summary || (job.current_result && job.current_result.job_id !== job.job_id)) return null;
  switch (job.template_result?.reason) {
    case "MULTIPLE_RECORDS":
    case "MIXED_DOCUMENT":
      return "recover.split";
    case "NO_SIGNAL":
    case "AMBIGUOUS":
      return "recover.template";
    default:
      return null;
  }
}

export function BatchRecovery({jobs, busy, running, onSubmit, stop}: {
  jobs: JobSummary[];
  busy: boolean;
  running: boolean;
  onSubmit: (ids: string[]) => void;
  stop: () => void;
}) {
  const {t} = useI18n();
  const [checked, setChecked] = useState<string[]>([]);
  const [confirming, setConfirming] = useState<string[]>([]);
  const candidates = jobs.filter(recoverable);
  const guided = candidates.some(nextBatchAction);
  const selected = candidates.filter(j => checked.includes(j.job_id));
  if (!candidates.length && !running) return null;
  return <section className="batch-recovery" aria-label={t("recover.title")}>
    <header><strong>{t("recover.title")} · {candidates.length}</strong>
      {running ? <button type="button" onClick={stop}>{t("recover.stop")}</button> :
        <button type="button" disabled={busy || !selected.length}
          onClick={() => setConfirming(selected.map(j => j.job_id))}>
          {t("recover.submit", {n:selected.length})}
        </button>}
    </header>
    <p>{t(guided ? "recover.reviewHelp" : "recover.help")}</p>
    {candidates.some(j=>j.status === "failed") &&
      <button type="button" className="link" disabled={busy}
        onClick={() => setChecked(candidates.filter(j => j.status === "failed").map(j => j.job_id))}>
        {t("recover.failed")}
      </button>}
    {candidates.map(j => {
      const action = nextBatchAction(j);
      return <div className="recovery-row" key={j.job_id}>
      <label><input type="checkbox" checked={checked.includes(j.job_id)} disabled={busy}
        onChange={e=>setChecked(e.target.checked ? [...checked,j.job_id] : checked.filter(id=>id!==j.job_id))}/>
        {j.filename || j.document_id}</label>
      <Status value={j.status}/>
      {action ? <a className="recovery-action" href={href({name:"workbench",jobId:j.job_id})}
        aria-label={t(action)+" · "+(j.filename || j.document_id)}>{t(action)} ↗</a> :
        <a href={href({name:"workbench",jobId:j.job_id,tab:"timeline"})}>
          {j.error_code || t("workbench.timeline")} · {j.job_id.slice(-7)}
        </a>}
      {action && j.template_result?.reason ? <small className="stop-guidance">{t(`template.${j.template_result.reason}`)}</small> :
        <StopGuidance job={j}/>}
    </div>;
    })}
    <Confirm open={confirming.length>0} onClose={()=>setConfirming([])}
      message={t("recover.confirm",{n:confirming.length})}
      onConfirm={()=>{
        if (!busy && confirming.every(id=>selected.some(j=>j.job_id===id))) onSubmit(confirming);
      }}/>
  </section>;
}

export function RecoveryReport({rows,busy,running,resume,stop,dismiss}:{
  rows: RecoveryRow[];
  busy: boolean;
  running: boolean;
  resume: () => void;
  stop: () => void;
  dismiss: () => void;
}) {
  const {t} = useI18n();
  const [confirming,setConfirming] = useState(false);
  const pending = rows.filter(resumable);
  const received = rows.filter(r=>r.child).length;
  const timeline = (jobId:string) => href({name:"workbench",jobId,tab:"timeline"});
  return <section className="panel recovery-report" aria-label={t("receipts.title")}>
    <header>
      <strong>{t("receipts.title")}</strong>
      <span role="status" className="num">{t("receipts.count",{n:received,total:rows.length})}</span>
      <span className="spacer"/>
      {running ? <button type="button" onClick={stop}>{t("recover.stop")}</button> : <>
        <button type="button" className="link" onClick={dismiss}>{t("receipts.close")}</button>
        {pending.length>0 && <button type="button" className="primary" disabled={busy}
          onClick={()=>setConfirming(true)}>{t("receipts.resume",{n:pending.length})}</button>}
      </>}
    </header>
    <p className="meta">{t(pending.length?"receipts.help":"receipts.info")}</p>
    <div className="receipt-list">
      {rows.map(({job,child,state,error})=><div key={job.job_id} className="receipt-item" data-state={state}>
        <span title={job.filename}>{job.filename || job.document_id}</span>
        <a href={timeline(job.job_id)}>{t("receipts.source")} · {job.job_id.slice(-7)}</a>
        <strong>{t(`receipts.${state}`)}</strong>
        {child ? <a href={timeline(child)}>{t("workbench.timeline")} · {child.slice(-7)} ↗</a>
          : <span className="meta">{error instanceof ApiError ? error.code : ""}</span>}
      </div>)}
    </div>
    <Confirm open={confirming} onClose={()=>setConfirming(false)}
      message={t("receipts.confirm",{n:pending.length})} onConfirm={resume}/>
  </section>;
}
