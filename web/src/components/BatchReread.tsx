import {useEffect, useRef, useState} from "react";
import {ApiError, assertSession, get, newKey, post, request, sessionGeneration} from "../api/client";
import type {JobResult, JobSummary, RevisionCompare} from "../api/types";
import {useI18n} from "../i18n";
import {waitForUploadSlot} from "../pages/serialUpload";
import {href} from "../router";
import {useSession} from "../session";
import {checkpoint, readCheckpoint, rereadLimit, type RereadRef} from "./rereadCheckpoint";
import {matchesReview, reviewFilters, summarizeComparison, type ComparisonSummary, type ReviewFilter} from "./batchComparison";
import {Status} from "./common";

type Meta = Pick<JobResult,"job_id"|"document_id"|"revision"|"local_ocr"> & {pages:number;accepted?:{job_id:string;engine:string}};
type Entry = {
  source:JobSummary; meta?:Meta; engine?:string; key:string; accepted?:string;
  state:"loading"|"ready"|"unavailable"|"queued"|"running"|"paused"|"succeeded"|"partial"|"failed"|"cancelled"|"unchecked";
  code?:string; partial?:boolean; result?:number; summary?:ComparisonSummary; base?:number;
};
const cap=rereadLimit;
const jobUrl=(id:string)=>"/api/v1/jobs/"+encodeURIComponent(id);

export function BatchReread({batchId,jobs,blocked,refresh,visible=true}:{batchId:string;jobs:JobSummary[];blocked:boolean;refresh:()=>void;visible?:boolean}){
  const {can,me}=useSession();
  const [saved,setSaved]=useState<RereadRef[]|null>(()=>me?readCheckpoint(me,batchId):null);
  const [restoreError,setRestoreError]=useState(false);
  const [volatile,setVolatile]=useState(false);
  const {t}=useI18n();
  const [chosen,setChosen]=useState<string[]>([]);
  const [rows,setRows]=useState<Entry[]>([]);
  const [filter,setFilter]=useState<ReviewFilter>("all");
  const [report,setReport]=useState(false);
  const [busy,setBusy]=useState(false);
  const [stop,setStop]=useState(false);
  const active=useRef<AbortController|null>(null);
  const stopping=useRef(false);
  useEffect(()=>()=>active.current?.abort(),[]);
  // Import stays mounted across navigation. Relinquish this copy of the
  // queue so a newer checkpoint from Jobs cannot be overwritten on return.
  useEffect(()=>{
    if(!visible){
      active.current?.abort();
      active.current=null;
      setBusy(false);
      setRows([]);
      setReport(false);
      setFilter("all");
      setChosen([]);
      setRestoreError(false);
    }else if(me)setSaved(readCheckpoint(me,batchId));
  },[visible,me,batchId]);
  const eligible=jobs.filter(j=>j.profile==="cpu" && j.result_revision && ["succeeded","partial"].includes(j.status)
    && (!j.current_result || (j.current_result.job_id===j.job_id && j.current_result.revision===j.result_revision)));
  const existing=eligible.filter(j=>j.rerun_base && j.rerun_base.revision < j.result_revision!);
  const selected=eligible.filter(j=>chosen.includes(j.job_id));
  if(!me||!can("jobs:create")||!can("jobs:read")||!can("trace:read")||!can("evidence:sensitive"))return null;

  const restore=async()=>{
    if(active.current||!saved)return;
    const ctl=new AbortController();
    active.current=ctl;
    const generation=sessionGeneration();
    const {signal}=ctl;
    setBusy(true);
    setRestoreError(false);
    try{
      const plan:Entry[]=[];
      for(const ref of saved){
        assertSession(generation);
        const url=jobUrl(ref.job);
        const {data:source}=await get<JobSummary>(url,signal);
        if(source.job_id!==ref.job||source.document_id!==ref.document||source.result_revision!==ref.revision||
           source.batch_id!==batchId||source.profile!=="cpu"||!["succeeded","partial"].includes(source.status))
          throw new Error("source");
        const {data:meta}=await request<Meta>("GET",url+"/result?projection=local_ocr",{signal,idempotencyKey:ref.key});
        if(meta.job_id!==ref.job||meta.document_id!==ref.document||meta.revision!==ref.revision)
          throw new Error("revision");
        const row:Entry={source,meta,key:ref.key,engine:ref.engine,state:"queued"};
        if(meta.accepted){
          if(meta.accepted.engine!==ref.engine||!meta.accepted.job_id)throw new Error("engine");
          row.accepted=meta.accepted.job_id;
          const {data}=await get<JobSummary>(jobUrl(row.accepted),signal);
          if(data.job_id!==row.accepted||data.document_id!==ref.document||data.batch_id!==batchId)
            throw new Error("document");
          if(data.status==="failed"||data.status==="cancelled"){
            row.state=data.status;
            row.code=data.error_code??undefined;
          }else if(data.status==="succeeded"||data.status==="partial"){
            if(!data.result_revision||data.result_revision<=meta.revision)throw new Error("result");
            row.state="unchecked";
            row.result=data.result_revision;
            row.partial=data.status==="partial";
          }else row.state="paused";
        }else if(!meta.local_ocr?.targets.some(e=>e.id===ref.engine)||
          (source.current_result&&source.current_result.job_id!==ref.job)){
          throw new Error("stale");
        }
        plan.push(row);
      }
      if(!signal.aborted)setRows(plan);
    }catch{
      if(!signal.aborted)setRestoreError(true);
    }finally{
      if(!signal.aborted)setBusy(false);
      if(active.current===ctl)active.current=null;
    }
  };
  const reset=()=>{
    if(!report)checkpoint(me,batchId);
    setFilter("all");
    setReport(false);
    setSaved(null);
    setRows([]);
    setChosen([]);
    setRestoreError(false);
    setVolatile(false);
  };

  const compare=async(row:Entry,signal:AbortSignal)=>{
    const base=row.base??row.meta?.revision;
    const target=row.result;
    if(!base||!target||target<=base)throw new Error("revision");
    const doc=row.source.document_id;
    const {data}=await get<RevisionCompare>("/api/v1/documents/"+encodeURIComponent(doc)+
      "/compare?base="+base+"&other="+target,signal);
    row.summary=summarizeComparison(data,doc,base,target);
    row.state=row.partial?"partial":"succeeded";
  };

  // Reading completed results must never enqueue work or replace a pending checkpoint.
  const openReport=async(plan:Entry[])=>{
    if(active.current)return;
    const ctl=new AbortController();
    const generation=sessionGeneration();
    active.current=ctl;
    setBusy(true);
    setReport(true);
    setFilter("all");
    setRows(plan);
    try{
      for(const item of plan){
        if(ctl.signal.aborted)break;
        if(item.summary)continue;
        const row:Entry={...item,state:"loading",code:undefined};
        try{
          assertSession(generation);
          await compare(row,ctl.signal);
        }catch(error){
          if(ctl.signal.aborted)return;
          row.state="unchecked";
          row.code=error instanceof ApiError?error.code:undefined;
        }
        if(!ctl.signal.aborted)setRows(prev=>prev.map(r=>r.source.job_id===row.source.job_id?row:r));
      }
    }finally{
      if(active.current===ctl)active.current=null;
      if(!ctl.signal.aborted)setBusy(false);
    }
  };

  const run=async(plan:Entry[],prepare=false)=>{
    if(active.current||blocked)return;
    const ctl=new AbortController();
    const generation=sessionGeneration();
    const {signal}=ctl;
    active.current=ctl;
    setFilter("all");
    stopping.current=false;
    setStop(false);
    setBusy(true);
    if(!prepare){
      // Write before sending even the first POST. Lost responses are resolved
      // from the same scoped key, never via a replacement submission.
      const refs=plan.flatMap(r=>r.engine&&r.meta?[{
        job:r.source.job_id, document:r.source.document_id, revision:r.meta.revision, engine:r.engine, key:r.key,
      }]:[]);
      const ok=checkpoint(me,batchId,refs);
      setSaved(ok?refs:null);
      setVolatile(!ok);
    }
    const publish=()=>{if(!signal.aborted)setRows(plan.map(r=>({...r})));};
    publish();
    try{
      for(const row of plan){
        if(signal.aborted||(!prepare && stopping.current))break;
        if(!prepare && !["queued","paused","unchecked"].includes(row.state))continue;
        assertSession(generation);
        const source=row.source;
        row.code=undefined;
        try{
          if(prepare){
            const {data}=await get<Meta>(jobUrl(source.job_id)+"/result?projection=local_ocr",signal);
            if(data.job_id!==source.job_id||data.document_id!==source.document_id||data.revision!==source.result_revision)
              throw new Error("revision");
            row.meta=data;
            row.engine=data.local_ocr?.targets[0]?.id;
            row.state=row.engine?"ready":"unavailable";
            publish();
            continue;
          }
          if(!row.meta||!row.engine||(!row.accepted&&!row.meta.local_ocr?.targets.some(e=>e.id===row.engine)))break;
          row.state="running";
          publish();
          if(!row.accepted){
            const {data}=await post<{job_id:string;rerun_of:string}>(jobUrl(source.job_id)+"/local-ocr",
              {engine:row.engine},{idempotencyKey:row.key,signal});
            if(data.rerun_of!==source.job_id||!data.job_id)throw new Error("source");
            row.accepted=data.job_id;
            publish();
          }
          if(signal.aborted)return;
          if(!row.result){
            if(!await waitForUploadSlot(row.accepted,signal))throw new Error("pending");
            assertSession(generation);
            const {data}=await get<JobSummary>(jobUrl(row.accepted),signal);
            if(data.job_id!==row.accepted||data.document_id!==source.document_id)throw new Error("document");
            if(data.status==="failed"||data.status==="cancelled"){
              row.state=data.status;
              row.code=data.error_code??undefined;
              publish();
              continue;
            }
            if(!["succeeded","partial"].includes(data.status)||!data.result_revision||data.result_revision<=row.meta.revision)
              throw new Error("result");
            row.result=data.result_revision;
            row.partial=data.status==="partial";
          }
          assertSession(generation);
          row.partial ||= source.status==="partial";
          await compare(row,signal);
        }catch(error){
          if(signal.aborted)return;
          row.code=error instanceof ApiError?error.code:undefined;
          // A lost POST response may still represent a running job. Resume with the
          // same key or poll the known job before admitting another document.
          row.state=prepare?"unavailable":row.result?"unchecked":"paused";
          publish();
          if(row.state==="paused")break;
        }
        publish();
      }
    }finally{
      if(active.current===ctl)active.current=null;
      if(!signal.aborted){
        if(!prepare&&plan.every(r=>["succeeded","partial","unavailable"].includes(r.state))){
          checkpoint(me,batchId);
          setSaved(null);
        }
        setBusy(false);
        setStop(false);
        if(!prepare)refresh();
      }
    }
  };
  const preparing=rows.some(r=>r.state==="loading");
  const pending=rows.filter(r=>["ready","queued","paused","unchecked"].includes(r.state));
  const frozen=rows.some(r=>r.accepted||r.state==="paused"||r.state==="queued");
  const total=rows.filter(r=>r.engine).length;
  const finished=rows.filter(r=>r.result||r.state==="failed"||r.state==="cancelled").length;
  return <details hidden={!saved&&!rows.length&&!eligible.length} className="panel batch-reread">
    <summary>{t("multi.title")}</summary>
    <p className="meta">{t("multi.guide")}</p>
    {!!rows.length && <p className="meta">{t("multi.native")}</p>}
    {volatile && <p role="alert" className="banner warn">{t("multi.volatile")}</p>}
    {saved&&!rows.length?<div>
      <p role="status">{t("multi.saved",{n:saved.length})}</p>
      {restoreError&&<p className="banner warn" role="alert">{t("multi.restoreError")}</p>}
      <div className="toolbar">
        <button type="button" disabled={busy} onClick={()=>void restore()}>{t(busy?"multi.loading":"multi.restore")}</button>
        <button type="button" disabled={busy} onClick={reset}>{t("multi.discard")}</button>
      </div>
    </div>:!rows.length?<>{!!existing.length && <div className="report-entry">
      <button type="button" disabled={busy} onClick={()=>void openReport(existing.map(source=>({
        source,key:source.job_id,state:"loading",base:source.rerun_base!.revision,
        result:source.result_revision!,accepted:source.job_id,
        partial:source.status==="partial"||source.rerun_base?.status==="partial",
      })))}>{t("report.open",{n:existing.length})}</button>
      <p className="meta">{t("report.guide")}</p>
    </div>}
    <fieldset disabled={blocked||busy}>
      <legend>{t("multi.pick",{n:selected.length})}</legend>
      <button type="button" onClick={()=>setChosen(selected.length?[]:eligible.slice(0,cap).map(j=>j.job_id))}>
        {t(selected.length?"lookup.clear":"multi.all")}</button>
      {eligible.map(j=><label key={j.job_id}><input type="checkbox" checked={chosen.includes(j.job_id)}
        disabled={selected.length>=cap&&!chosen.includes(j.job_id)}
        onChange={e=>setChosen(e.target.checked?[...chosen,j.job_id]:chosen.filter(id=>id!==j.job_id))}/>
        {j.filename??j.job_id} · {t("workbench.revision",{n:j.result_revision!})} · {j.job_id.slice(-6)}</label>)}
      <button type="button" disabled={!selected.length} onClick={()=>void run(selected.map(source=>({source,key:newKey("multi-ocr"),state:"loading"})),true)}>
        {t("multi.prepare")}</button>
    </fieldset></>:<>
      {report?<p>{t("report.guide")}</p>:<p>{t("rereadLocal.settings")} {t("rereadLocal.history")}</p>}
      {!report && frozen && <label className="reread-progress">
        {t("multi.progress",{n:finished,m:total})}
        <progress value={finished} max={total}/>
      </label>}
      {report&&busy&&<label className="reread-progress">
        {t("report.loading",{n:rows.filter(r=>r.state!=="loading").length,m:rows.length})}
        <progress value={rows.filter(r=>r.state!=="loading").length} max={rows.length}/>
      </label>}
      {!busy && rows.some(r=>r.summary) && <div className="review-filters" role="group" aria-label={t("report.filter")}>
        {reviewFilters.map(k=>{
          const count=rows.filter(r=>matchesReview(k,r)).length;
          return <button type="button" key={k} disabled={!count} aria-pressed={filter===k} onClick={()=>setFilter(k)}>
            {t(`report.${k}`)} · {count}
          </button>;
        })}
      </div>}
      <ol aria-live="polite">{rows.map((r,i)=>matchesReview(filter,r)&&<li key={r.source.job_id}>
        <strong>{r.source.filename??r.source.job_id} · {t("workbench.revision",{n:r.base??r.source.result_revision!})}{r.result && <> → {t("workbench.revision",{n:r.result})}</>}</strong>
        {r.engine && !r.meta?.local_ocr?.targets.some(e=>e.id===r.engine) && <span>{r.engine}</span>}
        {r.meta?.local_ocr?.targets.some(e=>e.id===r.engine)&&<label>{r.meta.local_ocr.configured} · {t("multi.pages",{n:r.meta.pages})} →
          <select aria-label={t("multi.target",{n:i+1})} value={r.engine} disabled={busy||frozen}
            onChange={e=>setRows(rows.map(x=>x===r?{...x,engine:e.target.value}:x))}>
            {r.meta.local_ocr.targets.map(e=><option key={e.id} value={e.id}>{e.name}</option>)}
          </select></label>}
        {["loading","ready","unavailable","paused","unchecked"].includes(r.state)
          ? <span>{t(`multi.${r.state as "loading"|"ready"|"unavailable"|"paused"|"unchecked"}`)}</span>:<Status value={r.state}/>}
        {r.code&&<code>{r.code}</code>}
        {r.summary&&<ReviewSummary summary={r.summary}/>}
        {r.accepted&&<a href={href({name:"workbench",jobId:r.accepted,tab:r.result?"revisions":"timeline",compare:r.result?r.base??r.source.result_revision??undefined:undefined})}>
          {t(r.result?"workbench.revisions":"workbench.timeline")} ↗</a>}
        {(r.state==="failed"||r.state==="cancelled")&&!busy&&<button type="button" disabled={blocked||!!pending.length||!r.meta?.local_ocr?.targets.some(e=>e.id===r.engine)}
          onClick={()=>void run(rows.map(x=>x===r?{...x,key:newKey("multi-ocr"),accepted:undefined,state:"queued"}:x))}>{t("multi.retry")}</button>}
      </li>)}</ol>
      <div className="toolbar">
        {report&&!busy&&!!pending.length&&<button type="button" onClick={()=>void openReport(rows)}>{t("report.retry")}</button>}
        {!report&&!busy&&!!pending.length&&<button type="button" className="primary" disabled={blocked||preparing}
          onClick={()=>void run(rows.map(r=>r.state==="ready"?{...r,state:"queued"}:{...r}))}>
          {t(frozen?"multi.resume":"multi.start",{n:pending.length})}</button>}
        {!report&&busy&&!preparing&&<button type="button" disabled={stop} onClick={()=>{stopping.current=true;setStop(true);}}>
          {t(stop?"multi.stopping":"multi.stop")}</button>}
        {!busy&&<button type="button" onClick={reset}>{t("multi.reset")}</button>}
      </div>
    </>}
  </details>;
}

function ReviewSummary({summary:s}:{summary:ComparisonSummary}){
  const {t}=useI18n();
  return <>
    <span>{t("multi.summary",{n:s.differences,m:s.uncertain})}</span>
    {!!s.regionGaps && <strong className="review-warn">{t("report.regionGaps",{n:s.regionGaps})}</strong>}
    {!!s.numberPages && <span>{t("report.numberPages",{n:s.numberPages})}</span>}
    {!!s.symbolChanges && <strong className="review-warn">{t("report.symbols",{n:s.symbolChanges})}</strong>}
    {!!s.stampHits && <span>{t("report.stampHits",{n:s.stampHits})}</span>}
    {!!s.moneyChanges && <strong className="review-warn">{t("report.moneyChanges",{n:s.moneyChanges})}</strong>}
    {!!s.conflicts && <strong className="review-warn">{t("report.conflicts",{n:s.conflicts})}</strong>}
    {!!s.unconfirmed && <span className="review-warn">{t("report.unconfirmed",{n:s.unconfirmed})}</span>}
    {!!s.fields && <span>{t("report.values",{n:s.fields})}</span>}
    {!!s.unresolved && <span>{t("report.candidates",{n:s.unresolved})}</span>}
    {!!s.citations && <span>{t("report.sources",{n:s.citations})}</span>}
    {!!s.tableIssuePages&&<span className="review-warn">{t("cross.tableBlocked",{n:s.tableIssuePages})}</span>}
    {s.cells&&<span>{t("cross.cellSummary",{same:s.cells.matched,diff:s.cells.changed,unknown:s.cells.unverified})}</span>}
    {!!s.cells?.context_count&&<span className="review-warn">{t("cross.contextCount",{n:s.cells.context_count})}</span>}
    {!!s.cells?.unpaired&&<span>{t("cross.unpaired",{n:s.cells.unpaired})}</span>}
    {s.limited&&<span className="review-warn">{t("report.limited")}</span>}
  </>;
}
