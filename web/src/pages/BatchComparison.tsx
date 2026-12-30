import { useState } from "react";
import { get } from "../api/client";
import type { BatchArenaView, BenchmarkMeta } from "../api/types";
import { ErrorBanner, Loading, useAsync } from "../components/common";
import { useI18n } from "../i18n";
import { compareBatch, edits } from "./compareBatch";

type Props = {report: BatchArenaView; select: (name:string)=>void};
export function BatchComparison({report, reports, initial, select}: Props & {reports: BenchmarkMeta[]; initial: string}) {
  const {t, locale} = useI18n();
  const [id, setId] = useState(initial);
  const choices = reports.filter(b=>b.benchmark_id!==report.benchmark_id && b.dataset===report.dataset &&
    b.ocr_metric===report.batch.ocr?.metric);
  return <section className="panel pair-panel" aria-label={t("compare.title")}>
    <div className="pair-top">
      <h3>{t("compare.title")}</h3>
      <label>{t("compare.baseline")} <select aria-label={t("compare.choose")} value={id} disabled={!choices.length} onChange={e=>setId(e.target.value)}>
        <option value="">{t(choices.length ? "compare.choose" : "compare.none")}</option>
        {choices.map(b=><option key={b.benchmark_id} title={b.scope ?? b.dataset} value={b.benchmark_id}>{b.benchmark_id} · CER {b.micro_cer == null ? "—" : b.micro_cer.toLocaleString(locale,{style:"percent",maximumFractionDigits:2})}</option>)}
      </select></label>
    </div>
    {id && <Results key={id} report={report} id={id} select={select}/>}
  </section>;
}

function Results({id,report,select}: Props & {id:string}) {
  const {t, locale} = useI18n();
  const [filter,setFilter] = useState("changed");
  const result = useAsync(signal=>get<BatchArenaView>(`/api/v1/benchmarks/${encodeURIComponent(id)}`,signal)
    .then(r=>r.data.batch ? compareBatch(r.data,report) : null),[id,report]);
  if (result.error) return <ErrorBanner error={result.error} onRetry={result.reload}/>;
  if (result.loading) return <Loading/>;
  if (!result.data) return <p className="banner warn" role="alert">{t("compare.invalid")}</p>;
  const {before,after,changed,pages}=result.data;
  const fmt=new Intl.NumberFormat(locale,{style:"percent",maximumFractionDigits:2,minimumFractionDigits:2});
  const rate=(v:number|null)=>v==null?"—":fmt.format(v);
  const signed=(v:number)=>v>0 ? "+"+v : String(v);
  const trend=(v:number)=>v>0?"err":v<0?"ok":"muted";
  const visible=pages.filter(p=>filter==="all" || (filter==="worse"?p.delta>0:p.delta!==0));
  const maxErrors=pages.reduce((n,p)=>Math.max(n,edits(p.before),edits(p.page)),1);
  const jump=(name:string)=>{
    select(name);
    document.getElementById("review-sample")?.focus();
  };
  return <>
    <div className="pair-summary">
      <div><span>{t("batchEval.cer")}</span><strong>{rate(before.micro_cer)} → {rate(after.micro_cer)}</strong></div>
      <div><span>{t("compare.errors")}</span><strong>{before.errors} → {after.errors}
        <small className={`status ${trend(after.errors-before.errors)}`}>{signed(after.errors-before.errors)}</small></strong></div>
      <div><span>{t("compare.pages")}</span><strong>{pages.filter(p=>p.delta<0).length} / {pages.filter(p=>p.delta>0).length}</strong></div>
      <div><span>{t("compare.fields")}</span><strong>{changed.length}</strong></div>
    </div>
    <div className="pair-top">
      <span className="meta">{t("compare.scope",{pages:pages.length,chars:after.reference_chars})}</span>
      <select aria-label={t("compare.filter")} value={filter} onChange={e=>setFilter(e.target.value)}>
        {(["changed","worse","all"] as const).map(k=><option key={k} value={k}>{t(`compare.${k}`)}</option>)}
      </select>
    </div>
    {visible.length ? <div className="table-scroll"><table className="data" aria-label={t("compare.pagesTable")}>
      <thead><tr><th>{t("batchEval.file")}</th><th>{t("batchEval.pages")}</th><th>{t("compare.errors")}</th>
        <th>{t("batchEval.substitutions")}</th><th>{t("batchEval.deletions")}</th><th>{t("batchEval.insertions")}</th><th>{t("compare.delta")}</th></tr></thead>
      <tbody>{visible.map(({sample,before:old,page,delta})=><tr key={JSON.stringify([sample,page.page])}>
        <th><button type="button" className="link" onClick={()=>jump(sample)}>{sample}</button></th><td>{page.page}</td>
        <td><div className="pair-count"><span>{edits(old)} → {edits(page)}</span>
          <span aria-hidden="true"><i style={{width:(100*edits(old)/maxErrors)+"%"}}/><i style={{width:(100*edits(page)/maxErrors)+"%"}}/></span>
        </div></td>
        <td>{signed(page.substitutions-old.substitutions)}</td><td>{signed(page.deletions-old.deletions)}</td>
        <td>{signed(page.insertions-old.insertions)}</td><td><span className={`status ${trend(delta)}`}>{signed(delta)}</span></td>
      </tr>)}</tbody>
    </table></div>:<p className="meta">{t("compare.empty")}</p>}
    {changed.length>0 && <details open><summary>{t("compare.fields")} · {changed.length}</summary>
      {changed.map(({sample,before:old,field})=><p key={JSON.stringify([sample,field.path])}>
        <button type="button" className="link" onClick={()=>jump(sample)}>{sample}</button> · {field.path} ·{" "}
        {t(`batchEval.${old.strict_match ? "exact":old.status}`)} → {t(`batchEval.${field.strict_match?"exact":field.status}`)}
      </p>)}
    </details>}
  </>;
}
