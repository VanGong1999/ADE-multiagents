import {useState} from "react";
import type {Field} from "../api/types";
import {hasKey,useI18n} from "../i18n";

export function criticalChecks(fields:Field[]){
  return fields.filter(f=>f.critical).map(field=>{
    const hidden=field.reasons.includes("REDACTED_BY_ACL");
    const corrected=field.review?.decision==="correct";
    const rejected=field.review?.decision==="reject" || field.disposition==="rejected";
    const evidence=hidden || rejected ? undefined : field.evidence[0] ?? field.review?.visual_region;
    const value=!hidden && !rejected && field.normalized!=null && field.normalized!=="";
    const conflict=field.reasons.some(r=>r==="FIELD_CONFLICT" || r==="OCR_SOURCE_CONFLICT" ||
      r==="CNY_WORDS_MISMATCH" || r==="CNY_TAX_MISMATCH" || r==="AMOUNT_DIGIT_COUNT_MISMATCH");
    const state=hidden ? "hidden" : rejected ? "rejected" : corrected ? "corrected"
      : field.review?.decision==="accept" ? "confirmed" : conflict ? "conflict"
      : !evidence ? field.derivation ? "derived" : "unlocated"
      : !value ? "invalid" : field.reasons.includes("CNY_WORDS_ONLY") ? "spelling" : field.disposition==="accepted" ? "accepted" : "pending";
    return {field,state,page:evidence?.page_index,value,actionable:!["hidden","rejected","corrected","confirmed","accepted"].includes(state)} as const;
  });
}

export function CriticalChecks({fields,open}:{fields:Field[];open:(field:Field)=>void}){
  const {t}=useI18n();
  const [only,setOnly]=useState(false);
  const [page,setPage]=useState(0);
  const all=criticalChecks(fields);
  if(!all.length)return null;
  const pending=all.filter(c=>c.actionable);
  const filter=only && pending.length>0;
  const rows=filter ? pending : all;
  const index=Math.min(page,Math.ceil(rows.length/6)-1);
  return <section className="critical-checks" aria-label={t("checks.title")}>
    <header>
      <strong>{t("checks.title")} · {all.length}</strong>
      <button type="button" aria-pressed={filter} disabled={!pending.length}
        onClick={()=>{setOnly(!filter);setPage(0);}}>{t("checks.attention",{n:pending.length})}</button>
    </header>
    <div className="check-columns">
      <span>{t("checks.field")}</span><span>{t("checks.source")}</span>
      <span>{t("checks.normalized")}</span><span>{t("checks.result")}</span>
    </div>
    {rows.slice(index*6,index*6+6).map(({field:f,page:p,state,value})=>{
      const key="inbox.focus."+f.path;
      return <button type="button" key={f.path} data-state={state} disabled={state==="hidden"}
        title={f.path} onClick={()=>open(f)} className="check-columns">
        <b>{hasKey(key)?t(key):f.path}</b>
        <span>{p===undefined?"—":t("workbench.page",{n:p+1})}</span>
        <bdi title={value?f.normalized??undefined:undefined}>{value?f.normalized:"—"}</bdi>
        <span>{t(`checks.${state}`)}</span>
      </button>;
    })}
    {rows.length>6 && <footer>
      <button type="button" disabled={index===0} onClick={()=>setPage(index-1)}>{t("flow.previous")}</button>
      <span>{index+1} / {Math.ceil(rows.length/6)}</span>
      <button type="button" disabled={(index+1)*6>=rows.length} onClick={()=>setPage(index+1)}>{t("flow.next")}</button>
    </footer>}
  </section>;
}
