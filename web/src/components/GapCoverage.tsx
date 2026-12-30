import type {TraceNode} from "../api/types";
import {useI18n} from "../i18n";

type Report = NonNullable<TraceNode["quality_summary"]>["gap_coverage"];

export function GapCoverage({report, sources, onPage}: {
  report: Report;
  sources: Set<number>;
  onPage: (index:number, gaps:true)=>void;
}) {
  const {t}=useI18n();
  if (!report?.pages.length) return null;
  const pages=report.pages;
  const total=pages.reduce((n,page)=>n+page.total,0);
  const tried=pages.reduce((n,page)=>n+page.tried,0);
  const recovered=pages.reduce((n,page)=>n+page.recovered,0);
  const retried=pages.reduce((n,page)=>n+page.retried,0);
  const second=pages.reduce((n,page)=>n+page.recovered_on_retry,0);
  const metrics=[
    ["used",recovered],["unresolved",tried-recovered],["untried",total-tried]
  ] as const;
  const ranked=[...pages].sort((a,b)=>(b.total-b.recovered)-(a.total-a.recovered) || a.page_index-b.page_index);
  return <section className="gap-coverage" aria-label={t("ade.gaps.title")}>
    <header><strong>{t("ade.gaps.title")}</strong><span>{t("ade.gaps.total",{n:total})}</span></header>
    <div className="gap-meter" aria-hidden="true">
      {metrics.map(([key,n])=><i key={key} data-kind={key} style={{width:(100*n/total)+"%"}}/>)}
    </div>
    <dl>{metrics.map(([key,n])=><div key={key}>
      <dt><i data-kind={key}/>{t(`ade.gaps.${key}`)}</dt><dd>{n}</dd>
    </div>)}</dl>
    {retried>0 && <p>{t("ade.gaps.retry",{n:retried,used:second})}</p>}
    <details>
      <summary>{t("ade.gaps.pages",{n:pages.length})}</summary>
      <small>{t("ade.gaps.scope")}</small>
      <div className="gap-pages">{ranked.map(page=>
        <button key={page.page_index} type="button" disabled={!sources.has(page.page_index)}
          onClick={()=>onPage(page.page_index,true)}>
          <strong>{t("workbench.page",{n:page.page_index+1})}</strong>
          <span>{t("ade.gaps.page",{used:page.recovered,total:page.total})}</span>
          <span>{t("ade.gaps.pending",{n:page.total-page.tried})}</span>
        </button>)}</div>
    </details>
  </section>;
}
