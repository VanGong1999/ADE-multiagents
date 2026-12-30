import { useState } from "react";

import { BatchTextSearch } from "./BatchTextSearch";
import { get } from "../api/client";
import type { JobSummary } from "../api/types";
import { useI18n } from "../i18n";
import { reviewReason } from "../i18n/reviewReason";
import { href } from "../router";
import { useSession } from "../session";
import { ErrorBanner, Loading, Status, useAsync } from "./common";

type Cell = {
  index:number; path:string; raw:string|null; normalized:string|null; truncated:boolean;
  alerts?:string[]; alert:string|null; critical:boolean; disposition:string; decision:"accept"|"correct"|"reject"|null; hidden:boolean; page:number|null;
};
type Preview = {job_id:string; document_id:string; revision:number; fields:Cell[]; omitted:number};
type Row = {job:JobSummary; result:Preview|null};
const names = {
  contract_no:"study.contract_no", party_a:"study.party_a", party_b:"study.party_b",
  sign_date:"study.sign_date", signer:"study.signer", amount:"inbox.amountLabel",
  invoice_no:"inbox.invoice_no", receipt_no:"inbox.receipt_no", total:"inbox.total",
  tax_rate:"inbox.tax_rate", tax_amount:"receipt.tax_amount", subtotal:"receipt.subtotal",
  merchant:"preview.merchant", address:"preview.address", invoice_code:"inbox.focus.invoice_code",
  issue_date:"inbox.focus.issue_date", tax:"inbox.tax",
} as const;

function warningCodes(cell: Cell) {
  if (cell.hidden || cell.decision) return [];
  return cell.alerts ?? (cell.alert ? [cell.alert] : []);
}

function FieldWarnings({cell}: {cell:Cell}) {
  const {t}=useI18n();
  return <>{warningCodes(cell).map(code=>
    <small key={code} className="preview-warning">{reviewReason(code,t)}</small>)}</>;
}

function fieldStatus(cell: Cell) {
  return cell.decision ? {accept:"confirmed",correct:"corrected",reject:"rejected"}[cell.decision] : cell.disposition;
}

function FieldLookup({rows,raw,label,visible}:{visible:boolean;rows:Row[];raw:boolean;label:(path:string)=>string}){
  const {t}=useI18n();
  const [query,setQuery]=useState("");
  const [textQuery,setTextQuery]=useState<string|null>(null);
  const [mode,setMode]=useState<"field"|"body"|"question">("field");
  const [question,setQuestion]=useState("");
  const [chosen,setChosen]=useState<string[]>([]);
  const normalize=(v:string)=>v.normalize("NFKC").toLowerCase().trim();
  const term=normalize(query);
  const selected=rows.filter(row=>chosen.includes(row.job.job_id));
  const results=selected.map(({job,result})=>{
    const cells=result?.fields.filter(cell=>{
      if(cell.hidden || !term)return false;
      const value=raw?cell.raw:cell.normalized;
      return [label(cell.path),cell.path,value??""].some(v=>normalize(v).includes(term));
    })??[];
    return {job,result,cells};
  });
  return <details className="batch-lookup" onToggle={e=>{if(!e.currentTarget.open)setMode("field");}}>
    <summary>{t("lookup.batch")}</summary>
    <p className="meta">{t("lookup.scope")}</p>
    <fieldset>
      <legend>{t("lookup.choose",{n:selected.length})}</legend>
      <button type="button" onClick={()=>setChosen(selected.length===rows.length?[]:rows.map(r=>r.job.job_id))}>
        {t(selected.length===rows.length?"lookup.clear":"lookup.selectAll")}
      </button>
      {rows.map(({job})=><label key={job.job_id}>
        <input type="checkbox" checked={chosen.includes(job.job_id)} onChange={e=>setChosen(e.target.checked?
          [...chosen,job.job_id]:chosen.filter(id=>id!==job.job_id))}/>
        {job.filename??job.job_id} · {t("workbench.revision",{n:job.result_revision!})} · {job.job_id.slice(-6)}
      </label>)}
    </fieldset>
    <div className="toolbar">
      <button type="button" aria-pressed={mode==="field"} onClick={()=>setMode("field")}>{t("lookup.fields")}</button>
      <button type="button" aria-pressed={mode==="body"} onClick={()=>setMode("body")}>{t("lookup.body")}</button>
      <button type="button" aria-pressed={mode==="question"} onClick={()=>setMode("question")}>{t("lookup.question")}</button>
    </div>
    {mode!=="field"?<BatchTextSearch visible={visible} key={JSON.stringify([mode,chosen])} jobs={selected.map(row=>row.job)}
      question={mode==="question"} query={mode==="question"?question:textQuery??query}
      setQuery={mode==="question"?setQuestion:setTextQuery}/>:<>
    <input type="search" aria-label={t("lookup.ask")} placeholder={t("lookup.ask")} value={query} maxLength={128}
      onChange={e=>setQuery(e.target.value)} disabled={!selected.length}/>
    {term && !!selected.length && <div className="batch-answers">
      {results.map(({job,result,cells})=><article key={job.job_id}>
        <strong>{job.filename??job.job_id} · {t("workbench.revision",{n:job.result_revision!})} · {job.job_id.slice(-6)}</strong>
        {!result?<p>{t("preview.failed")}</p>:<>
          {!cells.length && <p>{t("lookup.noField")}</p>}
          {cells.map(cell=>{
            const value=raw?cell.raw:cell.normalized;
            const usable=cell.page!==null && !cell.truncated && value!=null && cell.decision!=="reject";
            return <div key={cell.index}>
              <a href={href({name:"workbench",jobId:job.job_id,field:{revision:result.revision,index:cell.index}})}>
                {label(cell.path)} · {usable?value:t("lookup.withheld")} · {cell.page==null?t("preview.open"):t("workbench.page",{n:cell.page+1})} ↗
              </a>{" "}<Status value={fieldStatus(cell)} kind="disposition"/>
              <FieldWarnings cell={cell}/>
            </div>;
          })}
          {result.omitted>0&&<small>{t("preview.omitted",{n:result.omitted})}</small>}
        </>}
      </article>)}
    </div>}
    </>}
  </details>;
}

function Comparison({jobs,active}: {jobs:JobSummary[];active:boolean}) {
  const { t } = useI18n();
  const { can } = useSession();
  const view = can("reviews:read") ? "reviewed" : "extracted";
  const [column, select] = useState("");
  const [multiple, setMultiple] = useState(false);
  const [issues, setIssues] = useState(false);
  const [raw, showRaw] = useState(false);
  const batch = useAsync(async signal => {
    const rows: Row[] = [];
    // A large document may require a substantial projection server-side. Read one at a time.
    for (const job of jobs) {
      if (signal.aborted) break;
      try {
        const {data} = await get<Preview>(`/api/v1/jobs/${job.job_id}/result?view=${view}&projection=preview`, signal);
        const pinned = data.job_id===job.job_id && data.document_id===job.document_id && data.revision===job.result_revision;
        rows.push({job,result:pinned ? data : null});
      } catch (error) {
        if (signal.aborted) throw error;
        rows.push({job,result:null});
      }
    }
    return rows;
  }, [view]);
  if (batch.loading) return <Loading/>;
  if (batch.error) return <ErrorBanner error={batch.error} onRetry={batch.reload}/>;
  const rows = batch.data ?? [];
  const keys = [...new Set(rows.flatMap(row=>row.result?.fields.map(cell=>cell.path)??[]))];
  const label = (key:string) => Object.hasOwn(names,key) ? t(names[key as keyof typeof names]) : key;
  const matching = keys.includes(column) ? [column] : keys;
  const flagged = rows.filter(({result})=>result?.fields.some(cell=>
    matching.includes(cell.path) && warningCodes(cell).length>1));
  const visible = multiple ? rows.filter(row=>!row.result || flagged.includes(row))
    : rows.filter(({result})=>!result || !issues || result.fields.some(cell =>
    matching.includes(cell.path) && !cell.hidden && ["missing","needs_review","unsupported","unreadable","rejected"].includes(fieldStatus(cell))));
  const omitted = rows.reduce((total,row)=>total+(row.result?.omitted??0),0);
  return <>
    <div className="toolbar">
      <select aria-label={t("preview.choose")} value={column} onChange={e=>{select(e.target.value);setMultiple(false);}}>
        <option value="">{t("inbox.allFields")}</option>
        {keys.map(key=><option key={key} value={key}>{label(key)}</option>)}
      </select>
      <label><input type="checkbox" checked={issues || multiple} disabled={multiple} onChange={e=>setIssues(e.target.checked)}/>{t("preview.issues")}</label>
      {(flagged.length>0 || multiple) && <label><input type="checkbox" checked={multiple}
        onChange={e=>setMultiple(e.target.checked)}/>{t("preview.multiple",{n:flagged.length})}</label>}
      <label><input type="checkbox" checked={raw} onChange={e=>showRaw(e.target.checked)}/>{t("preview.raw")}</label>
      <button type="button" onClick={batch.reload}>{t("review.refresh")}</button>
    </div>
    <p className="meta">{t(view==="reviewed"?"preview.reviewed":"preview.extracted")} {t("preview.help")}
      {omitted>0 && " "+t("preview.omitted",{n:omitted})}</p>
    {rows.length>1 && <FieldLookup visible={active} rows={rows} raw={raw} label={label}/>}
    {!visible.length ? <p>{t("preview.none")}</p> :
      <div className="table-scroll"><table className="data" aria-label={t("preview.title")}>
        <thead><tr><th scope="col">{t("jobs.document")}</th>
          {matching.map(key=><th scope="col" key={key} title={key}>{label(key)}</th>)}
        </tr></thead>
        <tbody>{visible.map(({job,result})=>{
          const cells = new Map(result?.fields.map(cell=>[cell.path,cell]));
          return <tr key={job.job_id}><th scope="row">
            <a href={href({name:"workbench",jobId:job.job_id})}>{job.filename??job.job_id}</a>
            <small>{t("workbench.revision",{n:job.result_revision!})} · {job.job_id.slice(-6)}</small>
            {!result && <small role="alert">{t("preview.failed")}</small>}
            {result && !cells.size && <small>{t("preview.empty")}</small>}
          </th>
          {matching.map(path=>{
            const cell = cells.get(path);
            if (!cell || !result) return <td key={path}>—</td>;
            if (cell.hidden) return <td key={path}>{t("preview.hidden")}</td>;
            const value = raw ? cell.raw : cell.normalized;
            return <td key={path}>
              <a href={href({name:"workbench",jobId:job.job_id,field:{revision:result.revision,index:cell.index}})}>
                <strong>{value ?? (cell.raw!=null&&!raw ? t("preview.held") : t("preview.absent"))}{cell.truncated && value!=null && "…"}</strong>
                <small>{cell.page==null ? t("preview.open") : t("workbench.page",{n:cell.page+1})} ↗</small>
              </a>
              <Status value={fieldStatus(cell)} kind="disposition"/>
              <FieldWarnings cell={cell}/>
            </td>;
          })}</tr>;
        })}</tbody>
      </table></div>}
  </>;
}

export function BatchFields({jobs,visible=true}: {jobs:JobSummary[];visible?:boolean}) {
  const [expanded, setExpanded] = useState(false);
  const { t } = useI18n();
  const completed = jobs.filter(job=>job.result_revision!=null);
  const [offset, setOffset] = useState(0);
  if (!completed.length) return null;
  const start = offset < completed.length ? offset : 0;
  const page = completed.slice(start,start+20);
  const signature = page.map(job=>[job.job_id,job.result_revision,job.pending_reviews,job.review_snapshot].join(":")).join(",");
  return <section className="panel field-preview">
    <button type="button" aria-expanded={expanded} onClick={()=>setExpanded(!expanded)}>
      {expanded?"▾":"▸"} {t("preview.title")} · {completed.length}
    </button>
    {expanded && <>
      {completed.length>20 && <div className="toolbar">
        <button type="button" disabled={!start} onClick={()=>setOffset(start-20)}>{t("preview.prev")}</button>
        {start+1}–{start+page.length} / {completed.length}
        <button type="button" disabled={start+20>=completed.length} onClick={()=>setOffset(start+20)}>{t("preview.next")}</button>
      </div>}
      <Comparison active={visible} key={signature} jobs={page}/>
    </>}
  </section>;
}
