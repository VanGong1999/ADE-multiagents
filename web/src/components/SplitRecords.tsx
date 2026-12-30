import {useEffect,useMemo,useRef,useState} from "react";
import {ApiError,newKey,post} from "../api/client";
import type {JobResult,RecordRange} from "../api/types";
import {useI18n} from "../i18n";
import {go} from "../router";
import {useSession} from "../session";
import {ErrorBanner} from "./common";
import {names,useTemplateName} from "./TemplateRoute";

type Row = {first:boolean; template:string|null; failed:boolean};
type Heading = {page_index:number; atom_id:string; title:string};
type Outline = {revision:number; document_id:string; sections:Heading[]; sections_truncated:boolean};

export function propose(result:JobResult):Row[]{
  return result.document.pages.map(({page_index:i,outcome})=>{
    const saved=result.split?.ranges.find(r=>i>=r.start && i<r.end);
    const page=result.template_route?.pages[i];
    const failed=outcome==="failed";
    return {
      first:saved ? saved.start===i : i===0 || failed || !page?.continuation,
      template:failed ? null : saved ? saved.template : page?.label??null,
      failed,
    };
  });
}

function matchingCover(result:JobResult):boolean {
  const first=result.template_route?.pages[0];
  const body=result.template_route?.pages[1];
  if(first?.reason!=="NO_SIGNAL" || first.matches.purchase_contract!==1 ||
     Object.keys(first.matches).length!==1 || body?.label!=="purchase_contract" ||
     Object.keys(body.matches).length!==1)return false;
  const lines=(page:number)=>(result.document.pages[page]?.atoms??[])
    .filter(a=>a.kind==="line" && !a.attributes?.superseded_by && a.text)
    .map(a=>a.text!.trim());
  const code=(items:string[])=>{
    const ids=items.filter(line=>/合同(?:编号|编码|号码?)|协议编号/.test(line));
    return ids.length===1 ? /^合同编号 *[:：] *([A-Za-z0-9][A-Za-z0-9_/-]{3,63})$/.exec(ids[0]!)?.[1] : null;
  };
  const cover=lines(0),main=lines(1),id=code(cover);
  return !!id && id===code(main) && cover.some(line=>line.includes("合同名称")) &&
    main.some(line=>line.includes("甲方")) && main.some(line=>line.includes("乙方")) &&
    result.document.pages.slice(2).every((_,i)=>!lines(i+2).some(line=>/合同(?:编号|编码|号码?)|协议编号/.test(line)));
}

export function singleContract(result:JobResult):Row[]|null {
  const votes=result.template_route?.pages;
  if(result.split || !votes || votes.length<2 || votes.length!==result.document.pages.length ||
     result.template_route?.reason!=="NO_SIGNAL")return null;
  const start=votes[0]?.label==="purchase_contract" ? 0 : matchingCover(result) ? 1 : -1;
  if(start<0 || !votes.every((vote,i)=>vote.page_index===i && result.document.pages[i]?.outcome==="ok" &&
     (i<=start || vote.continuation || (vote.reason==="NO_SIGNAL" && Object.keys(vote.matches).length===0))))return null;
  return votes.map((_,i)=>({first:i===0,template:i===0?"purchase_contract":null,failed:false}));
}

export function group(rows:Row[]):RecordRange[]{
  const parts:RecordRange[]=[];
  rows.forEach(({first,template},i)=>{
    const previous=parts.at(-1);
    if(first || !previous) parts.push({start:i,end:i+1,template});
    else previous.end=i+1;
  });
  return parts;
}

export function SplitRecords({result,index,jump,active,filter,historical=false}:{
  historical?:boolean;
  result:JobResult; index:number; jump:(index:number,atom?:string)=>void;
  active:number|null; filter:(record:number|null)=>void;
}){
  const {t}=useI18n();
  const name=useTemplateName();
  const {can}=useSession();
  const {split,document_id,revision,revision_sha256}=result;
  const multiple=!split && ["MULTIPLE_RECORDS","MIXED_DOCUMENT"].includes(result.template_route?.reason??"");
  const contract=useMemo(()=>singleContract(result),[result]);
  const [expanded,setExpanded]=useState(multiple || !!contract);
  const [rows,update]=useState(()=>propose(result));
  const [outline,setOutline]=useState<Outline|null>(null);
  const [error,fail]=useState<unknown>(null);
  const [busy,setBusy]=useState<"split"|"classify"|null>(null);
  const request=useRef<AbortController|null>(null);
  const key=useRef("");
  useEffect(()=>()=>request.current?.abort(),[]);
  const edit=!historical&&can("jobs:create")&&can("evidence:sensitive");
  if((rows.length<2&&!split)||(!edit&&!split))return null;
  const ranges=group(rows);
  const pending=ranges.filter(r=>!r.template).length;
  const invalid=ranges.length>64 || pending===ranges.length ||
    ranges.some(r=>r.template && rows.slice(r.start,r.end).some(p=>p.failed));
  const page=(i:number)=>t("template.page",{n:i+1});
  const change=(i:number,patch:Partial<Row>)=>{
    key.current="";
    fail(null);
    update(old=>old.map((p,j)=>i===j?{...p,...patch}:p));
  };
  const submit=async(op:"classify"|"split")=>{
    if(request.current || (op==="split"&&invalid))return;
    const controller=new AbortController();
    request.current=controller;
    setBusy(op);
    fail(null);
    const url=`/api/v1/documents/${encodeURIComponent(document_id)}/${op}`;
    const {signal}=controller;
    try{
      if(op==="classify"){
        const {data}=await post<Outline>(url,{revision},{signal});
        if(data.document_id!==document_id || data.revision!==revision)throw new Error("PREVIEW_REVISION_MISMATCH");
        if(!signal.aborted)setOutline(data);
      }else{
        key.current ||= newKey("split");
        const {data}=await post<{job_id:string}>(url,{revision,revision_sha256,ranges},{signal,idempotencyKey:key.current});
        if(!signal.aborted)go({name:"workbench",jobId:data.job_id});
      }
    }catch(e){if(!signal.aborted)fail(e);}
    finally{request.current=null;if(!signal.aborted)setBusy(null);}
  };

  return <section className="record-split">
    {split&&<div className="record-picker">
      <header><strong>{t("split.ranges",{n:split.ranges.length})}</strong>
        <button type="button" aria-pressed={active===null} onClick={()=>filter(null)}>{t("split.all")}</button></header>
      <div>{split.ranges.map(r=><button type="button" key={r.index} aria-pressed={r.index===active}
        onClick={()=>{filter(r.index);jump(r.start);}}>
        <b>{String(r.index+1).padStart(2,"0")}</b>
        <span>{r.template?name(r.template):t("split.skip")}<small>{r.end===r.start+1?page(r.start):t("split.span",{a:r.start+1,b:r.end})}</small></span>
        <small>{t("split.fields",{n:r.fields})}</small>
      </button>)}</div>
    </div>}
    {edit&&<details open={expanded} onToggle={e=>setExpanded(e.currentTarget.open)}>
      <summary>{split?t("split.edit"):t("split.title")}</summary>
      {multiple&&<p>{t("split.proposed")}</p>}
      <p>{t("split.help")}</p>
      {contract&&<div className="banner info">
        <p>{t(result.template_route?.pages[0]?.label?"split.contractHint":"split.coverHint",{n:rows.length})}</p>
        <button type="button" disabled={!!busy} onClick={()=>{
          key.current="";fail(null);update(contract);
        }}>{t("split.oneContract")}</button>{" "}
        <button type="button" disabled={!!busy} onClick={()=>{
          key.current="";fail(null);update(propose(result));
        }}>{t("split.reset")}</button>
      </div>}
      <div className="record-editor">{rows.map((row,i)=>
        <div key={i} data-current={i===index}>
          <button type="button" aria-pressed={i===index} onClick={()=>jump(i)}>{page(i)}</button>
          <label><input type="checkbox" checked={row.first}
            disabled={!!busy||i===0||row.failed||rows[i-1]?.failed}
            aria-label={page(i)+" · "+t("split.first")}
            onChange={e=>change(i,{first:e.target.checked})}/>{t("split.first")}</label>
          {row.failed?<span>{t("split.failed")}</span>:row.first?
            <select aria-label={t("split.select",{n:i+1})} value={row.template??""} disabled={!!busy}
              onChange={e=>change(i,{template:e.target.value||null})}>
              <option value="">{t("split.skip")}</option>
              {Object.keys(names).map(id=><option key={id} value={id}>{name(id)}</option>)}
            </select>:<span>↳ {t("split.continue")}</span>}
        </div>
      )}</div>
      {outline?<div className="record-outline">
        {outline.sections.map(h=><button type="button" key={h.atom_id}
          onClick={()=>jump(h.page_index,h.atom_id)}>{page(h.page_index)} · {h.title}</button>)}
        {!outline.sections.length&&<p>{t("split.empty")}</p>}
        {outline.sections_truncated&&<p>{t("split.truncated")}</p>}
      </div>:<button type="button" className="record-index" disabled={!!busy} onClick={()=>void submit("classify")}>{t("split.outline")}</button>}
      <div className="split-preview" aria-label={t("split.preview")}>
        <strong>{t("split.preview")}</strong>
        {ranges.map((range,n)=><button key={range.start} type="button"
          aria-pressed={index>=range.start&&index<range.end} onClick={()=>jump(range.start)}>
          <b>{String(n+1).padStart(2,"0")}</b>
          <span>{range.template?name(range.template):t("split.skip")}</span>
          <small>{range.end===range.start+1?page(range.start):t("split.span",{a:range.start+1,b:range.end})}</small>
        </button>)}
      </div>
      <p>{t("split.note",{n:revision})}</p>
      <footer><span>{t("split.ranges",{n:ranges.length})}{pending>0&&<small>{t("split.pending",{n:pending})}</small>}</span>
        <button type="button" className="primary" disabled={!!busy||invalid} onClick={()=>void submit("split")}>
          {busy==="split"?t("split.saving"):t("split.submit")}
        </button>
      </footer>
      {ranges.length>64&&<p role="alert">{t("split.limit")}</p>}
      {error instanceof ApiError && error.code==="STALE_SPLIT"?<p role="alert">{t("split.stale")}</p>:error?<ErrorBanner error={error}/>:null}
    </details>}
  </section>;
}
