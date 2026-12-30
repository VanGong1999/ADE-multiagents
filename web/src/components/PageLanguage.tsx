import {useEffect,useRef,useState} from "react";
import {newKey,post} from "../api/client";
import type {LanguageChoice,PageLanguageRecord} from "../api/types";
import {useI18n} from "../i18n";
import {go} from "../router";
import {ErrorBanner} from "./common";

export function PageLanguage({jobId,entries,index,editable,blocked,jump}:{
  jobId:string; entries:Record<string,PageLanguageRecord>; index:number;
  editable:boolean; blocked:boolean; jump:(i:number)=>void;
}){
  const {t}=useI18n();
  const [open,setOpen]=useState(false);
  const [changes,setChanges]=useState<Record<string,LanguageChoice|"inherit">>({});
  const [busy,setBusy]=useState(false);
  const [error,fail]=useState<unknown>(null);
  const ctl=useRef<AbortController|null>(null);
  const key=useRef("");
  useEffect(()=>()=>ctl.current?.abort(),[]);
  const parts=Object.entries(changes);
  const current=entries[index];
  if(!current&&!parts.length&&!open)return null;
  const submit=async()=>{
    if(ctl.current||!editable||blocked||!parts.length)return;
    const c=new AbortController();
    ctl.current=c;
    setBusy(true);
    fail(null);
    key.current ||=newKey("page-languages");
    try{
      const {data}=await post<{job_id:string}>(`/api/v1/jobs/${encodeURIComponent(jobId)}/page-languages`,
        {pages:changes},{idempotencyKey:key.current,signal:c.signal});
      if(!c.signal.aborted)go({name:"workbench",jobId:data.job_id,tab:"timeline"});
    }catch(e){if(!c.signal.aborted)fail(e);}
    finally{ctl.current=null;if(!c.signal.aborted)setBusy(false);}
  };
  return <>
    <button type="button" className="language-trigger" aria-expanded={open} onClick={()=>setOpen(!open)}>
      {t("script.page")} · {current?t(`script.${current.language}`):"—"}{parts.length>0 && ` (${parts.length})`}
    </button>
    {open&&<section className="language-sheet" aria-label={t("script.page")}>
      <div className="language-tabs">{Object.entries(entries).map(([i,r])=>
        <button key={i} type="button" aria-pressed={Number(i)===index} data-changed={!!changes[i]} onClick={()=>jump(Number(i))}>
          {Number(i)+1} · {t(`script.${changes[i]??r.language}`)}{changes[i]?" *":""}
        </button>)}</div>
      {current && <div className="language-line">
        <strong>{t("workbench.page",{n:index+1})} · {t(`script.${current.source}`)} · {t(`script.${current.language}`)}</strong>
        {editable&&<select aria-label={t("script.change")} value={changes[index]??""} disabled={busy} onChange={e=>{
          const next={...changes};
          const value=e.target.value as LanguageChoice|"inherit"|"";
          if(value)next[index]=value;else delete next[index];
          key.current="";fail(null);setChanges(next);
        }}>
          <option value="">{t("script.keep")}</option>
          {(["eng","chi_sim","chi_sim+eng"] as const).filter(l=>l!==current.language).map(l=><option value={l} key={l}>{t(`script.${l}`)}</option>)}
          {current.source==="manual"&&<option value="inherit">{t("script.inherit")}</option>}
        </select>}
      </div>}
      {!!parts.length&&editable&&<>
        <small>{t(blocked?"script.turns":"script.new")}</small>
        <div className="language-line">
          <button type="button" disabled={busy} onClick={()=>{key.current="";fail(null);setChanges({});}}>{t("script.clear")}</button>
          <button type="button" className="primary" disabled={busy||blocked} onClick={()=>void submit()}>{t("script.confirm",{n:parts.length})}</button>
        </div>
      </>}
      {error?<ErrorBanner error={error}/>:null}
    </section>}
  </>;
}
