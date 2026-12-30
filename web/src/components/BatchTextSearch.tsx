import { useEffect, useRef, useState } from "react";

import { post } from "../api/client";
import type { JobSummary } from "../api/types";
import { useI18n } from "../i18n";
import { href } from "../router";

import { SourceComparison } from "./SourceComparison";
import { selectionKey, type TextMatch, type SourceSelection } from "./sourceMatch";

const topics=["payment","delivery","warranty","breach","renewal","termination","dispute","confidentiality"] as const;
type Response = {
  job_id:string; document_id:string; revision:number; pages:number; pages_with_text:number;
  offset:number; hits:(TextMatch & {lead?:boolean})[]; total:number;
  topic?:typeof topics[number]|null; statements?:number;
};
type Answer = {job:JobSummary; result:Response|null};

// Mounted for one selection. Changing files or closing the panel cancels remaining reads.
export function BatchTextSearch({jobs,query,setQuery,visible,question}:{question:boolean;visible:boolean;jobs:JobSummary[];query:string;setQuery:(s:string)=>void}) {
  const {t}=useI18n();
  const [pins,setPins]=useState<SourceSelection[]>([]);
  const remove=(key:string)=>setPins(old=>old.filter(item=>selectionKey(item)!==key));
  const [answers,setAnswers]=useState<Answer[]>([]);
  const [state,setState]=useState<"idle"|"reading"|"stopped"|"done">("idle");
  const active=useRef<AbortController|null>(null);
  useEffect(()=>()=>active.current?.abort(),[]);
  const stop=()=>{
    active.current?.abort();
    active.current=null;
    setState("stopped");
  };
  const [pageError,setPageError]=useState("");
  useEffect(()=>{
    if(!visible && active.current) stop();
  },[visible]);

  const changeQuery=(value:string)=>{
    stop();setState("idle");setAnswers([]);setPins([]);setQuery(value);
  };
  const search=async(page?:{job:JobSummary;offset:number},term=query)=>{
    if(active.current || !visible || !term.trim() || !jobs.length)return;
    const controller=new AbortController();
    active.current=controller;
    const {signal}=controller;
    const offset=page?.offset??0;
    setState("reading");
    setPageError("");
    if(!page){setAnswers([]);setPins([]);}
    for(const job of page?[page.job]:jobs){
      if(signal.aborted)return;
      let result:Response|null=null;
      try{
        const {data}=await post<Response>(`/api/v1/jobs/${job.job_id}/source-search`,
          {revision:job.result_revision,query:term.trim(),offset,...(question?{mode:"question"}:{})},{signal});
        if(data.job_id===job.job_id && data.document_id===job.document_id &&
           data.revision===job.result_revision && data.offset===offset && (!question || ((data.topic===null || (data.topic && topics.includes(data.topic))) && data.statements!==undefined)))
          result=data;
      } catch {
        // Never interpret a failed read as an empty document.
      }
      if(signal.aborted)return;
      if(page && !result)setPageError(job.job_id);
      else setAnswers(current=>page
        ?current.map(row=>row.job.job_id===job.job_id?{job,result}:row)
        :[...current,{job,result}]);
    }
    active.current=null;
    setState("done");
  };
  return <>
    <p className="meta">{t(question?"lookup.questionHint":"lookup.bodyHint")}</p>
    {question&&<div className="toolbar">
      {topics.map(topic=>{
        const example=t(`ask.${topic}`);
        return <button type="button" key={topic} disabled={!jobs.length||state==="reading"}
          onClick={()=>{changeQuery(example);void search(undefined,example);}}>{example}</button>;
      })}
    </div>}
    <form className="toolbar" onSubmit={e=>{e.preventDefault();void search();}}>
      <input type="search" value={query} maxLength={128} aria-label={t(question?"lookup.questionAsk":"lookup.bodyAsk")}
        placeholder={t(question?"lookup.questionAsk":"lookup.bodyAsk")} disabled={!jobs.length}
        onChange={e=>changeQuery(e.target.value)}/>
      <button type="submit" className="primary" disabled={!jobs.length||!query.trim()||state==="reading"}>{t(question?"lookup.answer":"lookup.run")}</button>
      {state==="reading"&&<button type="button" onClick={stop}>{t("lookup.stop")}</button>}
    </form>
    {state!=="idle" && <p role="status" className="meta">
      {state==="stopped" && t("lookup.stopped")} {t("lookup.progress",{n:answers.length,total:jobs.length,failed:answers.filter(a=>!a.result).length})}
    </p>}
    {question && answers.length>0 && <p className="meta" role="status">
      {answers.some(a=>a.result?.topic===null)?t("lookup.unsupportedQuestion"):
       t("lookup.answerCount",{n:answers.filter(a=>a.result?.statements).length,m:answers.filter(a=>a.result).length})}
    </p>}
    {!!answers.length && <div className="batch-answers">
      {answers.map(({job,result})=><article key={job.job_id}>
        <strong>{job.filename??job.job_id} · {t("workbench.revision",{n:job.result_revision!})} · {job.job_id.slice(-6)}</strong>
        {!result?<p>{t("preview.failed")}</p>:<>
          {question&&result.topic&&<p><strong>{t(`ask.${result.topic}`)}</strong>{" "}
            {result.statements?t("lookup.quotes",{n:result.statements}):t("lookup.abstain")}</p>}
          <p className="meta">{t("lookup.readPages",{n:result.pages_with_text,pages:result.pages})}{" "}
            {result.total?t("lookup.excerpts",{first:result.offset+1,last:result.offset+result.hits.length,total:result.total}):t("lookup.none")}</p>
          {(result.offset>0 || result.total>result.hits.length) && <div className="toolbar">
            <button type="button" disabled={!result.offset||state==="reading"} onClick={()=>void search({job,offset:Math.max(0,result.offset-12)})}>{t("flow.previous")}</button>
            <button type="button" disabled={result.offset+result.hits.length>=result.total||state==="reading"} onClick={()=>void search({job,offset:result.offset+result.hits.length})}>{t("flow.next")}</button>
            {pageError===job.job_id&&<span role="alert">{t("preview.failed")}</span>}
          </div>}
          {result.hits.map(hit=>{
            const item={jobId:job.job_id,documentId:job.document_id,revision:result.revision,filename:job.filename??job.job_id,hit};
            const key=selectionKey(item);
            const pinned=pins.some(pin=>selectionKey(pin)===key);
            return <div className="source-answer" key={key}>
            <button type="button" aria-pressed={pinned} disabled={!pinned && pins.length>=2}
              onClick={()=>pinned?remove(key):setPins(old=>old.length<2?[...old,item]:old)}>
              {t(pinned?"lookup.unpin":"lookup.pin")}
            </button>
            <a href={href({name:"workbench",jobId:job.job_id,source:{revision:result.revision,page:hit.page,atom:hit.atom_id}})}>
              {question && <small>{t(hit.lead?"lookup.lead":"lookup.quote")} · </small>}
              {t("lookup.page",{n:hit.page+1})} · {hit.before}<mark>{hit.match}</mark>{hit.after} ↗
            </a>
          </div>;})}
        </>}
      </article>)}
    </div>}
    {visible && !!pins.length && <SourceComparison items={pins} remove={remove}/>}
  </>;
}
