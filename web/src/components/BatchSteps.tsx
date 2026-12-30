import { ocrLabel } from "./ocrLabel";
import { useState } from "react";

import type { BatchStep, JobSummary } from "../api/types";
import { hasKey, useI18n } from "../i18n";
import { ReadIssueFilters } from "./ReadIssueFilters";
import { go, href, type ReadIssue } from "../router";
import { checkLabel, filters, outcomes, readingIssues, failureTotals, issueCount, pageTotals, type ComparisonFilter } from "./pageComparison";
import { Icon } from "./Icon";

const issues = new Set(["blocked", "failed", "partial", "cancelled"]);
const openAttempt = (job: JobSummary, step: BatchStep, check?:ComparisonFilter, issue?:ReadIssue) => href({
  name: "workbench", jobId: job.job_id, tab: "timeline", focus: {id: step.node_id, attempt: step.attempt, check, issue},
});

export function BatchSteps({jobs,selected,batchId}: {jobs: JobSummary[]; selected?:ComparisonFilter; batchId:string}) {
  const {t} = useI18n();
  const [focus, setFocus] = useState<string | null>(null);
  const [expanded, setExpanded] = useState(true);
  const [onlyIssues, setOnlyIssues] = useState(false);
  const stageName = (stage: string) => {
    const key = `ade.${stage}`;
    return hasKey(key) ? t(key) : stage;
  };
  const translated = (key: string, fallback = "") => hasKey(key) ? t(key) : fallback;
  const flagged = jobs.filter(job => issues.has(job.status) || job.pending_ocr_pages || job.progress?.first_read?.issues?.affected ||
    job.progress?.comparison?.conflict || job.progress?.comparison?.read_gaps || job.progress?.comparison?.optional_missing ||
    job.progress?.steps?.some(step => step.attempt > 1 || issues.has(step.status)));
  const setSelected=(check?:ComparisonFilter)=>go({name:"jobs",batchId,check});
  const scope=onlyIssues && flagged.length ? flagged : jobs;
  const {reported,checked,counts}=pageTotals(scope);
  const active=selected ?? null;
  const [problem,setProblem]=useState<ReadIssue|null>(null);
  const compared=active ? scope.filter(job=>job.progress?.comparison?.[active]) : scope;
  const receipts=compared.flatMap(j=>j.progress?.first_read?[j.progress.first_read]:[]);
  const totals={...readingIssues(receipts),...failureTotals(receipts)};
  const issue=problem && totals[problem] ? problem : null;
  const visible=issue ? compared.filter(job=>job.progress?.first_read && issueCount(job.progress.first_read,issue)) : compared;
  const labelFor=(k:ComparisonFilter)=>t(checkLabel(k));
  const withSources=visible.filter(job=>job.progress?.first_read);
  const stages = new Set<string>();
  let peak: {job: JobSummary; step: BatchStep; ms: number} | undefined;
  for (const job of visible) {
    for (const step of job.progress?.steps ?? []) {
      stages.add(step.stage);
      if (step.run_ms != null && (!peak || step.run_ms > peak.ms)) peak = {job, step, ms: step.run_ms};
    }
  }
  if (!stages.size && !active) return null;
  // A split has only the last three steps. Do not let the newest row reorder full plans.
  const sequence=["inspect","render","recognize","reconcile","ground","extract","verify","repair","finalize"];
  const columns = [...sequence.filter(s=>stages.has(s)),...Array.from(stages).filter(s=>!sequence.includes(s))];
  const stageRuns = columns.map(stage => {
    const runs = visible.flatMap(job => (job.progress?.steps ?? [])
      .filter(step => step.stage === stage).map(step => ({job, step})));
    return {stage, runs, done: runs.filter(({step}) => step.status === "succeeded").length};
  });
  const focused = stageRuns.find(group => group.stage === focus);
  const showReviews = visible.some(job => job.pending_reviews != null);
  return <section className="panel batch-steps" aria-label={t("batchSteps.title")}>
    <header>
      <button type="button" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}
        aria-label={t(expanded ? "batchSteps.collapse" : "batchSteps.expand")}>
        <Icon name="chevron" size={15} style={{transform:expanded ? "rotate(90deg)" : ""}}/>
        {t("batchSteps.title")}
      </button>
      {peak && <a className="step-peak" href={openAttempt(peak.job, peak.step)}>
        <Icon name="clock" size={14}/>{t("batchSteps.longest")}
        <span>{peak.job.filename ?? peak.job.job_id}</span>
        <b>{stageName(peak.step.stage)} · {peak.ms} ms</b>
      </a>}
      {expanded && flagged.length > 0 && <label>
        <input type="checkbox" checked={onlyIssues} onChange={e => setOnlyIssues(e.target.checked)}/>
        {t("batchSteps.issues", {n:flagged.length})}
      </label>}
    </header>
    {expanded && <>
      {(reported>0 || active) && <div className="batch-checks" role="group" aria-label={t("batchChecks.title")}>
        <div className="check-filters">
          <button type="button" data-check="all" aria-pressed={!active} onClick={()=>setSelected()}>
            <b>{t("batchChecks.title")}</b>
            <span>{t("batchChecks.included",{n:counts.pages,files:reported})}</span>
          </button>
          {filters.filter(k=>k!=="read_gaps" || checked>0 || k===active).map(k=><button type="button" key={k} data-check={k} disabled={!counts[k] && k!==active}
            aria-pressed={active===k} onClick={()=>setSelected(active===k?undefined:k)}>
            <span>{labelFor(k)}</span><b>{counts[k]}</b>
          </button>)}
        </div>
        <div className="meta">{scope.length>reported && <strong>{t("batchChecks.unreported",{n:scope.length-reported})} · </strong>}
          {checked<reported && <strong>{t("batchChecks.legacy",{n:reported-checked})} · </strong>}
          {t("batchChecks.hint")}</div>
      </div>}
      {totals.affected>0 && <div className="batch-read-issues">
        <ReadIssueFilters counts={totals} selected={issue} select={setProblem}/>
        <span className="meta" role="status">{t("readFilter.summary",{n:visible.length,total:compared.length,reported:receipts.length})}</span>
      </div>}
      <div className="stage-guide">
        <div className="meta">{t("batchSteps.stageHelp")}</div>
        <div className="stage-options">
          {stageRuns.map(({stage, runs, done}) => <button type="button" key={stage}
            aria-pressed={focused?.stage===stage}
            aria-label={t("batchSteps.completed",{stage:stageName(stage),done,total:runs.length})}
            onClick={()=>setFocus(focus===stage ? null : stage)}>
            {stageName(stage)} <b>{done}/{runs.length}</b>
            <progress value={done} max={runs.length} aria-label={stageName(stage)}/>
          </button>)}
        </div>
        {focused && <div className="stage-detail">
          <strong>{stageName(focused.stage)}</strong>
          <span>{translated("stageGuide."+focused.stage)}</span>
          <ul>{focused.runs.map(({job,step}) => <li key={job.job_id+"/"+step.node_id}>
            <a href={openAttempt(job,step)}>{job.filename ?? job.job_id} · {step.node_id} ↗</a>
            <span>{translated("status."+step.status, step.status)}
              {step.run_ms!=null && " · "+step.run_ms+" ms"}</span>
          </li>)}</ul>
        </div>}
      </div>
      {withSources.length>0 && <div className="source-guide meta">
        <strong>{t("firstRead.title")}</strong> {t("firstRead.hint")}
      </div>}
      {!visible.length && active ? <p role="status">{t("batchChecks.empty",{category:labelFor(active)})}</p> :
      <div className="steps-scroll">
        <table aria-label={t("batchSteps.title")}>
          <thead><tr><th scope="col">{t("jobs.document")}</th>
            {reported>0 && <th scope="col">{active?labelFor(active):t("batchChecks.title")}</th>}
            {columns.map(stage => <th scope="col" key={stage}>{stageName(stage)}</th>)}
            {showReviews && <th scope="col">{t("jobs.reviewStatus")}</th>}
          </tr></thead>
          <tbody>{visible.map(job => {
            const file = job.filename ?? job.job_id;
            const comparison=job.progress?.comparison;
            const sources=job.progress?.first_read;
            const recognize=job.progress?.steps?.find(step=>step.node_id==="recognize");
            const reconcile=job.progress?.steps?.find(step=>step.node_id==="reconcile");
            const detail=comparison ? filters.filter(k=>comparison[k]!=null).map(k=>labelFor(k)+" · "+comparison[k]).join(" / "):"";
            return <tr key={job.job_id}>
              <th scope="row" title={file + " · " + job.job_id}>
                <span>{file}</span><small>{job.job_id.slice(-7)}{job.result_revision && " · "+t("workbench.revision",{n:job.result_revision})}</small>
                {sources && recognize && <a className="first-read" href={openAttempt(job,recognize,undefined,issue??undefined)}>
                  <b>{t("firstRead.dual",{n:sources.dual_ocr_pages,total:sources.pages})}</b>
                  {Object.entries(sources.engine_pages).sort(([a],[b])=>a.localeCompare(b)).map(([id,count])=>
                    <em key={id}>{id==="PDF_TEXT"?t("firstRead.native"):ocrLabel(id)} × {count}</em>)}
                  {issue && sources.issues && <b>{t(`readFilter.${issue}`,{n:issueCount(sources,issue)})} ↗</b>}
                  {sources.issues && !issue && <em className="source-issue">{t("firstRead.issues",sources.issues)}</em>}
                </a>}
              </th>
              {reported>0 && <td>{comparison && reconcile ?
                <><a className="check-strip" href={openAttempt(job,reconcile,active??undefined)} title={detail} aria-label={file+" · "+(active?labelFor(active)+" · "+comparison[active]:detail)}>
                  <span aria-hidden="true">{outcomes.map(k=>comparison[k]>0 &&
                    <i key={k} data-check={k} style={{flex:comparison[k]}}/>)}</span>
                  {active ? comparison[active]+" / "+comparison.pages : t("batchChecks.pages",{n:comparison.pages})}
                </a>
                {!!comparison.read_gaps && <a className="gap-link" href={openAttempt(job,reconcile,"read_gaps")}>
                  <Icon name="alert" size={12}/>{labelFor("read_gaps")} · {comparison.read_gaps}
                </a>}</> : "—"}</td>}
              {columns.map(stage => {
                const steps = job.progress?.steps?.filter(step => step.stage === stage);
                return <td key={stage}>{steps?.length ? steps.map(step => {
                  const key = `status.${step.status}`;
                  const status = step.status === "blocked" ? t("batchProgress.blocked") : hasKey(key) ? t(key) : step.status;
                  const ms = step.run_ms == null ? "" : `${step.run_ms} ms`;
                  const attempt = t("workbench.attempt") + " " + step.attempt;
                  const retry=step.node_id.startsWith("recognize#");
                  const label = [file, retry?t("retry.title"):stageName(stage), step.node_id, attempt, status, ms].filter(Boolean).join(" · ");
                  return <a key={step.node_id} href={openAttempt(job, step)} aria-label={label} title={label}
                    data-stage={stage} data-state={step.status} className="step-run">
                    {step.status === "succeeded" && <Icon name="check" size={13}/>}
                    {issues.has(step.status) && <Icon name="alert" size={13}/>}
                    {retry?t("retry.short")+" · "+status:step.status === "succeeded" && ms ? ms : status}
                    {step.attempt > 1 && <b>×{step.attempt}</b>}
                    {peak && peak.ms > 0 && step.run_ms != null &&
                      <i style={{width:(step.run_ms / peak.ms * 100) + "%"}}/>}
                  </a>;
                }) : job.record_summary && sequence.slice(0,5).includes(stage) ?
                  <span className="step-reused">{t("record.reuse",{n:job.record_summary.source_revision})}</span> : "—"}</td>;
              })}
              {showReviews && <td>
                {job.pending_reviews ? <a className="step-review" href={href({name:"workbench",jobId:job.job_id,tab:"reviews"})}>
                  {t("upload.reviewCount", {n:job.pending_reviews})}
                </a> : job.pending_reviews === 0 ? t("jobs.noOpen") : "—"}
              </td>}
            </tr>;
          })}</tbody>
        </table>
      </div>}
      <div className="meta">{t("batchSteps.help")}</div>
    </>}
  </section>;
}
