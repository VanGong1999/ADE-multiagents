import type { JobDetail } from "../api/types";
import { hasKey, useI18n } from "../i18n";
import { href, type StepFocus } from "../router";
import { StopGuidance } from "./BatchProgress";
import { Status } from "./common";

type Step = JobDetail["nodes"][number];

export function currentSteps(nodes:Step[]) {
  const steps = new Map<string,Step>();
  for (const step of nodes) {
    const previous=steps.get(step.node_id);
    if (!previous || step.attempt>previous.attempt) steps.set(step.node_id,step);
  }
  return [...steps.values()];
}

export function RunProgress({job,open,mayUpload}:{
  job:JobDetail;
  open:(focus:StepFocus)=>void;
  mayUpload:boolean;
}) {
  const {t,dateTime}=useI18n();
  const steps=currentSteps(job.nodes);
  const done=steps.filter(n=>n.status==="succeeded").length;
  const stopped=job.status==="cancelled" || job.status==="failed";
  const failure=job.status==="failed" ? steps.find(n=>n.status==="failed" && n.error_code===job.error_code
    && (!job.stop_detail || (job.stop_detail.stage===(n.stage??n.node_id) && n.attempt===job.stop_detail.attempt))) : undefined;
  const focus=failure ?? steps.find(n=>n.status==="running") ?? steps.find(n=>n.status==="ready");
  const openStep=(n:Step)=>open({id:n.node_id,attempt:n.attempt});
  const count=t("runBoard.done",{n:done,total:steps.length});
  return <section className="run-board" aria-label={t("runBoard.title")}>
    <header>
      <div className="run-heading"><span>{t("runBoard.title")}</span><Status value={job.status}/></div>
      <h2>{job.filename || job.document_id}</h2>
      <div className="meta">{dateTime(job.created_at)} · {job.profile}</div>
      <div className="run-count"><strong aria-live="polite">{count}</strong>
        {job.error_code && <code>{job.error_code}</code>}</div>
      <div className="run-stripe" aria-hidden="true">{steps.map(n=><span key={n.node_id} data-state={n.status}/>)}</div>
      {stopped ? <StopGuidance job={job}/> : <p className="meta">{t("runBoard.watch")}</p>}
    </header>
    <ol>
      {steps.map((n,index)=>{
        const label=`flow.${n.stage??n.node_id}`;
        const help=label+".help";
        return <li key={n.node_id}><button type="button" data-state={n.status} aria-current={n===focus?"step":undefined}
          onClick={()=>openStep(n)}>
          <span className="run-step-id">{String(index+1).padStart(2,"0")}</span>
          <span><strong>{hasKey(label)?t(label):n.node_id}</strong>
            {n.attempt>1 && <small> · {t("workbench.attempt")} {n.attempt}</small>}
            {hasKey(help) && <small className="run-help">{t(help)}</small>}</span>
          <Status value={n.status}/><span aria-hidden="true">›</span>
        </button></li>;
      })}
    </ol>
    <footer>
      <a href={href({name:"jobs",batchId:job.batch_id??undefined})}>{job.batch_id?t("runBoard.batch"):t("runBoard.jobs")}</a>
      {stopped && mayUpload && <a href={href({name:"upload"})}>{t("runBoard.import")}</a>}
      {failure && <button type="button" className="primary" onClick={()=>openStep(failure)}>{t("stopDetail.open")}</button>}
    </footer>
  </section>;
}
