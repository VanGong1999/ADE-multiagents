import {useEffect, useRef, useState} from "react";
import {newKey, post} from "../api/client";
import {useI18n} from "../i18n";
import {go} from "../router";
import {ErrorBanner} from "./common";
import type {Rotation} from "./PageCanvas";

export type PreviewTurns = Record<number, Rotation>;

export function PageTurns({jobId, turns, clear, jump, editable, locked, setLocked}: {
  jobId:string; turns:PreviewTurns; clear:()=>void; jump:(index:number)=>void;
  editable:boolean; locked:boolean; setLocked:(pending:boolean)=>void;
}) {
  const {t}=useI18n();
  const [error,setError]=useState<unknown>(null);
  const request=useRef<AbortController|null>(null);
  const key=useRef("");
  useEffect(()=>()=>request.current?.abort(),[]);
  const changes=Object.entries(turns);
  if (!changes.length) return null;
  const submit=async()=>{
    if(!editable || request.current) return;
    const controller=new AbortController();
    request.current=controller;
    setLocked(true);
    setError(null);
    key.current ||= newKey("page-turns");
    try {
      const {data}=await post<{job_id:string}>(`/api/v1/jobs/${encodeURIComponent(jobId)}/page-turns`,
        {turns},{idempotencyKey:key.current,signal:controller.signal});
      if (!controller.signal.aborted) go({name:"workbench",jobId:data.job_id,tab:"timeline"});
    } catch(e) {
      if (!controller.signal.aborted) setError(e);
    } finally {
      request.current=null;
      if(!controller.signal.aborted) setLocked(false);
    }
  };
  return <div className="page-turns">
    <div className="page-turn-actions">
      <strong>{t("turns.preview")}</strong>
      <div className="page-turn-list">
        {changes.map(([i,angle])=><button type="button" key={i} onClick={()=>jump(Number(i))}>
          {t("workbench.page",{n:Number(i)+1})} ↻ {angle}°
        </button>)}
      </div>
      <button type="button" disabled={locked} onClick={clear}>{t("turns.reset")}</button>
      {editable && <button type="button" className="primary" disabled={locked} onClick={()=>void submit()}>
        {t(locked?"turns.sending":"turns.confirm")}
      </button>}
    </div>
    <small>{t(editable?"turns.hint":"turns.readonly")}</small>
    {error ? <ErrorBanner error={error}/> : null}
  </div>;
}
