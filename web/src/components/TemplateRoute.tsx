import {useEffect,useRef,useState} from "react";
import {newKey,post} from "../api/client";
import type {JobResult, Evidence, Field} from "../api/types";
import {useI18n} from "../i18n";
import {go} from "../router";
import {useSession} from "../session";
import {ErrorBanner} from "./common";

export const names = {
  purchase_contract:"upload.contractTemplate", purchase_receipt:"upload.receiptTemplate",
  vat_invoice:"upload.invoiceTemplate", certificate:"template.certificate",
  business_license:"template.license", red_header_notice:"template.notice",
} as const;

export function useTemplateName() {
  const {t}=useI18n();
  return (id:string) => Object.hasOwn(names,id) ? t(names[id as keyof typeof names])
    : id==="auto" ? t("template.auto") : id || t("upload.schemaNone");
}

export function TemplateRoute({result,index,jump,focus}:{
  result:JobResult; index:number; jump:(index:number)=>void; focus:(ev:Evidence)=>void
}) {
  const {t}=useI18n();
  const name=useTemplateName();
  const {can}=useSession();
  const route=result.template_route;
  const [choice,choose]=useState("");
  const [error,setError]=useState<unknown>(null);
  const [pending,setPending]=useState(false);
  const key=useRef("");
  const active=useRef<AbortController|null>(null);
  useEffect(()=>()=>active.current?.abort(),[]);
  if(!route) return null;
  const checkSerial=route.pages.some(p=>p.link_basis==="invoice_reconciled");
  const manual=can("trace:read") && can("jobs:create") &&
    !["MIXED_DOCUMENT","MULTIPLE_RECORDS","FAILED_PAGE"].includes(route.reason??"");
  const previewTemplate=(manual&&choice)||(route.reason&&route.pages[index]?.label);
  const submit=async()=>{
    if(!choice || active.current) return;
    const controller=new AbortController();
    active.current=controller;
    setPending(true);
    setError(null);
    key.current ||= newKey("manual-template");
    try{
      const {data}=await post<{job_id:string}>(`/api/v1/jobs/${encodeURIComponent(result.job_id)}/rerun?template=${encodeURIComponent(choice)}`,undefined,
        {idempotencyKey:key.current,signal:controller.signal});
      if(!controller.signal.aborted) go({name:"workbench",jobId:data.job_id,tab:"timeline"});
    }catch(e){if(!controller.signal.aborted) setError(e);}
    finally {active.current=null;if(!controller.signal.aborted)setPending(false);}
  };
  return <details className="template-route" open={!route.label||checkSerial} data-review={!route.label||checkSerial}>
    <summary>{t("template.decision")} · {route.label ? name(route.label) : t("template.hold")}</summary>
    <div>
      <p>{route.reason ? t(`template.${route.reason}`) : t("template.criteria")}</p>
      <div className="template-pages">{route.pages.map(p=>
        <button type="button" key={p.page_index} aria-pressed={p.page_index===index} onClick={()=>jump(p.page_index)}>
          <strong>{t("template.page",{n:p.page_index+1})}</strong>
          <span>{p.link_basis ? t(`template.link.${p.link_basis}`) : p.continuation ? t("template.annex") : Object.entries(p.matches).map(([id,count])=>name(id)+" · "+t("template.cues",{n:count})).join(" / ") || t("template.hold")}</span>
        </button>)}</div>
      {manual &&
        <><div className="template-change">
          <select value={choice} disabled={pending} aria-label={t("template.override")}
            onChange={e=>{choose(e.target.value);key.current="";setError(null);}}>
            <option value="">{t("template.override")}</option>
            {Object.keys(names).filter(id=>id!==route.label).map(id=><option key={id} value={id}>{name(id)}</option>)}
          </select>
          <button type="button" className="primary" disabled={!choice||pending} onClick={()=>void submit()}>{t("template.new")}</button>
        </div>
        {choice && <small>{t("template.history")}</small>}
        {error ? <ErrorBanner error={error}/> : null}</>}
      {previewTemplate && can("jobs:create") && can("evidence:sensitive") &&
        result.document.pages[index]?.outcome==="ok" &&
        <PagePreview key={JSON.stringify([result.revision_sha256,index,previewTemplate])}
          result={result} index={index} template={previewTemplate} focus={focus}/>}
    </div>
  </details>;
}

function PagePreview({result,index,template,focus}:{
  result:JobResult; index:number; template:string; focus:(ev:Evidence)=>void;
}){
  const {t}=useI18n();
  const name=useTemplateName();
  const [fields,setFields]=useState<Field[]|null>(null);
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState<unknown>(null);
  const active=useRef<AbortController|null>(null);
  useEffect(()=>()=>active.current?.abort(),[]);
  const preview=async()=>{
    if(active.current) return;
    const controller=new AbortController();
    active.current=controller;
    setBusy(true);
    setError(null);
    try{
      const {data}=await post<{fields:Field[];page_index:number;revision:number;revision_sha256:string;document_id:string;persisted:boolean;schema:{source:string;name:string}}>(
        `/api/v1/documents/${encodeURIComponent(result.document_id)}/extract`,
        {revision:result.revision,page_index:index,schema:{template}},{signal:controller.signal});
      if(data.document_id!==result.document_id || data.page_index!==index || data.revision!==result.revision ||
         data.revision_sha256!==result.revision_sha256 || data.persisted!==false ||
         data.schema?.source!=="template" || data.schema.name!==template)
        throw new Error("PREVIEW_REVISION_MISMATCH");
      if(!controller.signal.aborted)setFields(data.fields.filter(f=>f.raw && f.evidence[0]?.page_index===index));
    }catch(e){if(!controller.signal.aborted)setError(e);}
    finally{active.current=null;if(!controller.signal.aborted)setBusy(false);}
  };
  return <div className="template-preview">
    <strong>{name(template)} · {t("template.page",{n:index+1})}</strong>
    <p>{t("template.draft")}</p>
    {fields && <p role="status">{fields.length?t("template.found",{n:fields.length}):t("template.noMatch")}</p>}
    {fields ? fields.map(f=>
      <button key={f.name} type="button" onClick={()=>{const ev=f.evidence[0];if(ev)focus(ev);}}>
        <span>{f.provenance?.label && <>{f.provenance.label} · </>}{f.name}</span><b>{f.raw}</b>
      </button>)
      : <button type="button" className="primary" disabled={busy} onClick={()=>void preview()}>
        {t("template.preview",{n:index+1})}
      </button>}
    {error ? <ErrorBanner error={error}/> : null}
  </div>;
}
