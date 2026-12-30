import {BatchReread} from "../components/BatchReread";
import { useEffect, useRef, useState } from "react";

import { get, newKey, post, qs } from "../api/client";
import type { JobList, JobSummary } from "../api/types";
import { BatchProgress, BatchReviewLinks, StopGuidance } from "../components/BatchProgress";
import { recoverJobs, resumable, type RecoveryRow } from "../components/recoverJobs";
import { BatchRecovery, RecoveryReport } from "../components/BatchRecovery";
import { BatchFields } from "../components/BatchFields";
import { BatchSteps } from "../components/BatchSteps";
import { BatchDownload } from "../components/BatchDownload";
import { Icon } from "../components/Icon";
import { Confirm, Empty, ErrorBanner, Loading, RequestId, Status, useAsync } from "../components/common";
import { useI18n } from "../i18n";
import { go, href } from "../router";
import { useSession } from "../session";

const STATUSES = ["", "queued", "running", "cancelling", "succeeded", "partial", "failed", "cancelled"];
const ACTIVE = new Set(["queued", "running", "cancelling"]);

export default function Jobs({batchId,check}: {batchId?:string; check?:import("../components/pageComparison").ComparisonFilter}) {
  const [history, setHistory] = useState(false);
  const [recovering, setRecovering] = useState(false);
  const [report,setReport] = useState<RecoveryRow[]>([]);
  const recovery = useRef<AbortController | null>(null);
  const stopping = useRef(false);
  useEffect(()=>()=>recovery.current?.abort(),[]);
  const { t, dateTime } = useI18n();
  const { can } = useSession();
  const [checked, setChecked] = useState<string[]>([]);
  const [currentOnly,setCurrentOnly] = useState(false);
  const canExport = can("exports:create") && can("evidence:sensitive");
  const [search, setSearch] = useState("");
  const [query, setQuery] = useState("");
  const term = search.trim();
  useEffect(() => {
    const timer = window.setTimeout(() => setQuery(term), 200);
    return () => window.clearTimeout(timer);
  }, [term]);
  const [paging, setPaging] = useState(false);
  const generation = useRef(0);
  const canReview = can("reviews:read");
  const [conflictsOnly, setConflictsOnly] = useState(false);
  const [amountFilter,setAmountFilter] = useState("");
  const [pendingOnly, setPendingOnly] = useState(false);
  const [status, setStatus] = useState("");
  const [tail, setTail] = useState<{ first: JobList; jobs: JobSummary[]; next: string | null } | null>(null);
  const [cancelling, setCancelling] = useState<string | null>(null);
  const pendingReruns = useRef(new Set<string>());
  const rerunKeys = useRef(new Map<string, string>());
  const [rerunning, setRerunning] = useState<Set<string>>(new Set());
  const [rerunReceipt, setRerunReceipt] = useState<{ jobId: string; filename: string } | null>(null);
  const [actionError, setActionError] = useState<unknown>(null);
  const params = { batch_id:batchId, batch_history:batchId && history ? "true":undefined, status, q: query, include_progress: "true", include_steps: batchId ? "true" : undefined, limit: 50,
    include_review_counts: canReview ? "true" : undefined,
    amount_review: canReview && amountFilter ? amountFilter : undefined,
    source_conflicts_only: canReview && conflictsOnly ? "true" : undefined,
    pending_review_only: canReview && pendingOnly ? "true" : undefined };
  const filter = qs(params);
  const page = useAsync(async signal => {
    const { data } = await get<JobList>(`/api/v1/jobs${filter}`, signal);
    return { filter, data };
  }, [filter]);
  const first = query === term && page.data?.filter === filter ? page.data.data : null;
  const currentTail = first && tail?.first === first ? tail : null;
  const cursor = currentTail ? currentTail.next : first?.next_cursor;
  useEffect(() => {
    setTail(null);
    setPaging(false);
    return () => { generation.current += 1; };
  }, [filter, term, page.data]);
  const more = async () => {
    if (!first || !cursor || paging || page.loading) return;
    const epoch = generation.current;
    setPaging(true);
    setActionError(null);
    try {
      const { data } = await get<JobList>(`/api/v1/jobs${qs({ ...params, cursor })}`);
      if (epoch !== generation.current) return;
      setTail({ first, jobs: [...(currentTail?.jobs ?? []), ...data.jobs], next: data.next_cursor });
    } catch (e) {
      if (epoch === generation.current) setActionError(e);
    } finally {
      if (epoch === generation.current) setPaging(false);
    }
  };
  const act = async (fn: () => Promise<unknown>) => {
    setActionError(null);
    try {
      await fn();
      page.reload();
    } catch (e) {
      setActionError(e);
    }
  };
  const rerun = async (job: JobSummary) => {
    const id = job.job_id;
    if (recovery.current || pendingReruns.current.has(id)) return;
    pendingReruns.current.add(id);
    setRerunning(new Set(pendingReruns.current));
    const key = rerunKeys.current.get(id) ?? newKey("rerun");
    rerunKeys.current.set(id, key);
    try {
      await act(async () => {
        const { data } = await post<{ job_id: string }>(`/api/v1/jobs/${id}/rerun`, undefined, { idempotencyKey: key });
        setRerunReceipt({ jobId: data.job_id, filename: job.filename ?? job.document_id });
        rerunKeys.current.delete(id);
      });
    } finally {
      pendingReruns.current.delete(id);
      setRerunning(new Set(pendingReruns.current));
    }
  };
  const rows = [...new Map([...(first?.jobs ?? []), ...(currentTail?.jobs ?? [])].map(j => [j.job_id, j])).values()];
  const totals = rows.reduce((sum, {amount_review:a}) => a ? {
    open:sum.open+a.pending-a.second, second:sum.second+a.second, closed:sum.closed+a.closed,
  } : sum, {open:0,second:0,closed:0});
  const amountCount = totals.open+totals.second+totals.closed;
  const showErrors = rows.some(j=>j.error_code || ["failed","partial","cancelled"].includes(j.status));
  const active = rows.filter(j=>ACTIVE.has(j.status)).length;
  const exportable = rows.filter(j=>j.result_revision != null);
  const currentResults = exportable.filter(j=>j.current_result?.job_id===j.job_id && j.current_result.revision===j.result_revision);
  const attention = rows.filter(j=>j.pending_reviews).length;
  useEffect(()=>{
    if (!batchId || !active || page.loading || page.error || paging || currentTail || recovering) return;
    const timer = window.setTimeout(page.reload, 2500);
    return ()=>window.clearTimeout(timer);
  },[active,batchId,page.loading,page.error,page.reload,paging,currentTail,recovering,filter]);
  const canRecover = batchId && !history && can("jobs:create") && can("trace:read") && can("jobs:read");
  const recoveryBusy = recovering || page.loading || rerunning.size>0;
  const recover = async (ids?:string[]) => {
    if (!batchId || !canRecover || recovery.current || pendingReruns.current.size) return;
    const snapshot: RecoveryRow[] = ids
      ? rows.filter(j=>ids.includes(j.job_id)).map(job=>({job,state:"waiting"}))
      : report.map(row=>resumable(row) ? {job:row.job,state:"waiting"} : row);
    const jobs = snapshot.filter(row=>row.state==="waiting").map(row=>row.job);
    if (!jobs.length || (ids && jobs.length!==ids.length)) return;
    setReport(snapshot);
    const ctl = new AbortController();
    recovery.current = ctl;
    stopping.current = false;
    setRecovering(true);
    setActionError(null);
    try {
      await recoverJobs(jobs,batchId,ctl.signal,()=>stopping.current,receipt=>{
        setReport(items=>items.map(row=>row.job.job_id===receipt.job.job_id ? receipt : row));
      });
    } finally {
      recovery.current = null;
      if (!ctl.signal.aborted) { setRecovering(false); page.reload(); }
    }
  };
  const selected = rows.filter(j => j.result_revision && checked.includes(j.job_id)).map(j => j.job_id);
  const refresh = () => { generation.current += 1; page.reload(); };
  return (
    <>
      <div className="page-heading"><div><h1>{t("jobs.title")}</h1><p>{t("jobs.subtitle")}</p></div>{can("jobs:create") ? <a className="button primary" href={href({name: "upload"})}><Icon name="upload" size={16}/>{t("upload.title")}</a> : null}</div>
      {batchId && <section className="panel batch-summary" aria-label={t("groups.title")}>
        <header>
          <div><strong>{t("groups.title")} · {batchId.slice(-8)}</strong>
            <a href={href({name:"jobs"})}>{t("groups.all")}</a></div>
          <label><input type="checkbox" checked={history} disabled={recovering}
            onChange={e=>{setHistory(e.target.checked);setChecked([]);setActionError(null);setRerunReceipt(null);}}/>
            {t("groups.history")}</label>
        </header>
        <p className="meta">{t(history?"groups.past":"groups.latest")}</p>
        {first && <div className="batch-metrics">
          <span>{t("groups.shown")}<b>{rows.length}</b></span>
          <span>{t("groups.active")}<b>{active}</b></span>
          <span>{t("groups.ready")}<b>{exportable.length}</b></span>
          {canReview && <span>{t("groups.review")}<b>{attention}</b></span>}
          {can("evidence:sensitive") && !history &&
            <a className="button" href={href({name:"references",batchId})}>{t("ref.open")}</a>}
          {canReview && !history && <a className="button primary batch-review-open"
            href={href({name:"reviews",batchId})}><Icon name="reviews" size={14}/>{t("inbox.title")}</a>}
          {canExport && !history && exportable.length>0 && exportable.length<=20 &&
            <button type="button" onClick={()=>setChecked(selected.length===exportable.length?[]:exportable.map(j=>j.job_id))}>
              {t(selected.length===exportable.length?"groups.none":"groups.select")}</button>}
        </div>}
        {canReview && amountCount>0 && <div className="amount-summary">
          <strong>{t("amounts.summary",{n:amountCount})}</strong>
          <div aria-hidden="true">
            {(["open","second","closed"] as const).map(stage=> <i key={stage} data-stage={stage} style={{flex:totals[stage]}}/>)}
          </div>
          {(["open","second","closed"] as const).map(stage=>
            <span key={stage} data-stage={stage}>{t(`amounts.count_${stage}`,{n:totals[stage]})}</span>)}
        </div>}
      </section>}
      {batchId && <BatchReread key={batchId} batchId={batchId} jobs={history?[]:rows} blocked={history||recovering||rerunning.size>0||active>0} refresh={page.reload}/>}
      {batchId && <BatchFields jobs={rows}/>}
      {batchId && rows.length > 0 && <BatchSteps jobs={rows} selected={check} batchId={batchId}/>}
      <div className="toolbar filter-bar">
        <div className="search-control"><Icon name="search" size={16}/><input type="search" aria-label={t("jobs.search")} maxLength={256} placeholder={t("jobs.searchHint")} value={search} onChange={(e) => { setChecked([]); setSearch(e.target.value); }}/></div>
        <label htmlFor="job-status" style={{ margin: 0 }}>
          {t("jobs.status")}
        </label>
        <select id="job-status" value={status} onChange={(e) => { generation.current += 1; setStatus(e.target.value); setActionError(null); setChecked([]); }}>
          {STATUSES.map((s) => (
            <option key={s} value={s}>
              {s ? t(`status.${s}` as "status.queued") : t("jobs.all")}
            </option>
          ))}
        </select>
        {canReview && <label><input type="checkbox" checked={pendingOnly} onChange={e => {
          generation.current += 1; setPendingOnly(e.target.checked); setChecked([]); setActionError(null);
        }}/> {t("jobs.pendingOnly")}</label>}
        {canReview && <label><input type="checkbox" checked={conflictsOnly} onChange={e => {
          generation.current += 1; setConflictsOnly(e.target.checked); setChecked([]); setActionError(null);
        }}/> {t("ade.pendingFiles")}</label>}
        {canReview && <select aria-label={t("amounts.filter")} value={amountFilter} onChange={e=>{
          generation.current += 1; setAmountFilter(e.target.value); setChecked([]); setActionError(null);
        }}>
          <option value="">{t("amounts.all")}</option>
          <option value="pending">{t("amounts.pendingFilter")}</option>
          <option value="second">{t("amounts.secondFilter")}</option>
          <option value="closed">{t("amounts.closedFilter")}</option>
        </select>}
        <span className="spacer" />
        {canExport && !batchId && (selected.length>0 || currentResults.length>1) &&
          <button type="button" disabled={page.loading||paging}
            onClick={()=>{
              setCurrentOnly(!selected.length);
              setChecked(selected.length?[]:currentResults.slice(0,20).map(j=>j.job_id));
            }}>
            {selected.length?t("groups.none"):t(currentResults.length>20?"groups.first20":"groups.currentResults",{n:currentResults.length})}
          </button>}
        <span className="meta num">{t("jobs.scope", {shown: rows.length})}</span>
        <button type="button" onClick={refresh} disabled={page.loading} aria-label={t("jobs.refresh")}><Icon name="refresh" size={15}/><span>{t("jobs.refresh")}</span></button>
      </div>
      {canRecover && <>
        {report.length>0 && <RecoveryReport rows={report} busy={recoveryBusy} running={recovering}
          resume={()=>void recover()} stop={()=>{stopping.current=true;}} dismiss={()=>setReport([])}/>}
        {!recovering && !report.some(resumable) &&
          <BatchRecovery jobs={rows} busy={recoveryBusy} running={false}
            onSubmit={ids=>void recover(ids)} stop={()=>{stopping.current=true;}}/>}
      </>}
      {rerunReceipt && <div className="banner" role="status">
        {t("jobs.rerunCreated", { file: rerunReceipt.filename })}{" "}
        <a href={href({ name: "workbench", jobId: rerunReceipt.jobId })}>{t("jobs.openRerun")}</a>
      </div>}
      {actionError ? <ErrorBanner error={actionError} /> : null}
      {page.error ? <ErrorBanner error={page.error} onRetry={page.reload} /> : null}
      {!first && (!page.error || term !== query) ? <Loading /> : null}
      {first && rows.length === 0 ? <Empty>{amountFilter ? t("amounts.noMatch") : canReview && pendingOnly ? t("jobs.noPendingMatch") : search ? t("jobs.noMatch") : t("state.empty")}{search ? <p><button type="button" onClick={() => setSearch("")}>{t("jobs.reset")}</button></p> : null}</Empty> : null}
      {rows.length > 0 ? (
        <div className="panel table-scroll" style={{ padding: 0 }}>
          {canExport && selected.length > 0 && <BatchDownload selected={selected} jobs={rows} latest={batchId?!history:currentOnly}
            scope={batchId && !history ? rows.map(j=>({target:"download-"+j.job_id,name:j.filename||j.job_id,jobId:j.job_id})):undefined}
            refresh={()=>{setChecked([]);page.reload();}}/>}
          <table className="data job-list" aria-label={t("jobs.title")}>
            <thead>
              <tr>
                <th>{t("jobs.parseStatus")}</th>
                <th>{t("jobs.document")}</th>
                <th>{t("workbench.timeline")}</th>
                {canReview && <th>{t("jobs.reviewStatus")}</th>}
                <th>{t("jobs.created")}</th>
                {showErrors && <th>{t("jobs.error")}</th>}
                <th>{t("jobs.actions")}</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((j) => (
                <tr key={j.job_id} id={"download-"+j.job_id} tabIndex={-1} className="clickable" onDoubleClick={() => go({ name: "workbench", jobId: j.job_id })}>
                  <td>
                    <div className="document-cell">{canExport && j.result_revision != null && <input type="checkbox"
                      aria-label={t("batchDownload.include", { file: j.filename || j.job_id })}
                      checked={checked.includes(j.job_id)} disabled={selected.length >= 20 && !checked.includes(j.job_id)}
                      onChange={e => {
                        if(e.target.checked)setCurrentOnly(false);
                        setChecked(e.target.checked ? [...selected, j.job_id] : selected.filter(id => id !== j.job_id));
                      }}/>}
                      <Status value={j.status} />
                    </div>
                    <small className="job-profile">{t("jobs.mode")} · {j.profile}</small>
                  </td>
                  <td>
                    <a className="job-file" href={href({ name: "workbench", jobId: j.job_id })}>
                      <Icon name="file" size={14}/> {j.filename || j.document_id}
                    </a><div title={j.document_id}><RequestId id={j.job_id} label={t("jobs.identifier")} /></div>
                    {!batchId && j.batch_id && <a className="batch-open" href={href({name:"jobs",batchId:j.batch_id})}>
                      {t("groups.open")} · {j.batch_id.slice(-8)}
                    </a>}
                  </td>
                  <td><BatchProgress job={j}/></td>
                  {canReview && <td>{j.pending_reviews || j.amount_review?.closed
                    ? <BatchReviewLinks job={j}/>
                    : <span className="meta">{j.current_result && j.result_revision && j.current_result.job_id!==j.job_id?t("record.history"):j.pending_reviews===0?t("jobs.noOpen"):"—"}</span>}</td>}
                  <td className="num meta">{dateTime(j.created_at)}</td>
                  {showErrors && <td className="mono">{j.error_code ?? "—"}<StopGuidance job={j}/></td>}
                  <td>
                    <div className="toolbar" style={{ margin: 0 }}>
                      <a href={href({ name: "workbench", jobId: j.job_id })}>{t("jobs.open")}</a>
                      {ACTIVE.has(j.status) && can("jobs:cancel") ? (
                        <button type="button" className="danger" onClick={() => setCancelling(j.job_id)}>
                          {t("jobs.cancel")}
                        </button>
                      ) : null}
                      {!ACTIVE.has(j.status) && can("jobs:create") && can("trace:read") ? (
                        <button
                          type="button"
                          disabled={recovering || rerunning.has(j.job_id)}
                          onClick={() => void rerun(j)}
                        >
                          {t("jobs.rerun")}
                        </button>
                      ) : null}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
      {cursor ? (
        <button type="button" onClick={() => void more()} disabled={paging || page.loading} style={{ marginTop: 12 }}>
          {paging ? t("state.loading") : t("jobs.more")}
        </button>
      ) : null}
      <Confirm
        open={cancelling !== null}
        message={t("jobs.cancelConfirm")}
        onClose={() => setCancelling(null)}
        onConfirm={() => {
          const id = cancelling;
          if (id) void act(() => post(`/api/v1/jobs/${id}/cancel`));
        }}
      />
    </>
  );
}
