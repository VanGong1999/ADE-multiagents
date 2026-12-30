import {useEffect, useRef, useState} from "react";
import {createPortal} from "react-dom";
import {ApiError, newKey, post} from "../api/client";
import type {JobResult} from "../api/types";
import {useI18n} from "../i18n";
import {go} from "../router";
import {ErrorBanner} from "./common";

type Props = {
  source: NonNullable<JobResult["local_ocr"]>;
  jobId: string;
  revision: number;
  pages: number;
  blocked: boolean;
};

export function LocalReread({source,jobId,revision,pages,blocked}:Props) {
  const {t}=useI18n();
  const dialog=useRef<HTMLDialogElement>(null);
  const active=useRef<AbortController|null>(null);
  const keys=useRef(new Map<string,string>());
  const [target,setTarget]=useState(source.targets[0]?.id??"");
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState<unknown>(null);
  useEffect(()=>()=>active.current?.abort(),[]);
  const submit=async()=>{
    if(active.current || blocked || !source.targets.some(e=>e.id===target))return;
    const controller=new AbortController();
    active.current=controller;
    const key=keys.current.get(target)??newKey("local-ocr");
    keys.current.set(target,key);
    setError(null);
    setBusy(true);
    try {
      const {data}=await post<{job_id:string}>(`/api/v1/jobs/${encodeURIComponent(jobId)}/local-ocr`,
        {engine:target},{idempotencyKey:key,signal:controller.signal});
      if(!controller.signal.aborted){
        dialog.current?.close();
        go({name:"workbench",jobId:data.job_id,tab:"timeline"});
      }
    } catch (err) {
      if(!controller.signal.aborted)setError(err);
    } finally {
      active.current=null;
      if(!controller.signal.aborted)setBusy(false);
    }
  };
  const known=error instanceof ApiError
    ? (["OCR_IN_PROGRESS","STALE_LOCAL_OCR","LOCAL_OCR_UNAVAILABLE"] as const).find(code=>code===error.code)
    : undefined;
  return <>
    <button type="button" className="local-reread-trigger" disabled={blocked||busy} aria-haspopup="dialog"
      onClick={()=>dialog.current?.showModal()}>{t("rereadLocal.title")}</button>
    {createPortal(<dialog ref={dialog} className="local-reread" aria-labelledby="local-read-title"
      onKeyDown={e=>e.stopPropagation()} onCancel={e=>{if(busy)e.preventDefault();}}>
      <h2 id="local-read-title">{t("rereadLocal.title")}</h2>
      <p>{t("rereadLocal.source",{revision,pages,engine:source.configured})}</p>
      <fieldset disabled={busy}>
        <legend>{t("rereadLocal.choose")}</legend>
        {source.targets.map(engine=><label key={engine.id}>
          <input type="radio" name="local-reader" checked={engine.id===target}
            onChange={()=>{setTarget(engine.id);setError(null);}}/>
          <span><strong>{engine.name}</strong><small>{engine.id==="E01"||engine.id==="E04"||engine.id==="E09"?t(`rereadLocal.${engine.id}`):t("models.textOnly")}</small></span>
        </label>)}
      </fieldset>
      <p>{t("rereadLocal.settings")}</p>
      <p className="revision-note">{t("rereadLocal.history")}</p>
      {known?<p className="banner warn" role="alert">{t(`rereadLocal.${known}`)}</p>:
        error?<ErrorBanner error={error}/>:null}
      <footer>
        <button type="button" disabled={busy} onClick={()=>dialog.current?.close()}>{t("rereadLocal.cancel")}</button>
        <button type="button" className="primary" disabled={busy||blocked||!target} onClick={()=>void submit()}>
          {t(busy?"rereadLocal.pending":"rereadLocal.submit")}</button>
      </footer>
    </dialog>,document.body)}
  </>;
}
