import {useEngineNames} from "./engineNames";
import {issuePages,issueTypes,type Issue} from "./agentIssues";
import { comparisonKinds, type ComparisonKind, type PageCounts } from "./readingRows";
import {AttemptRecovery} from "./AttemptRecovery";
import {ContractCoverage} from "./ContractCoverage";
import {GapCoverage} from "./GapCoverage";
import { ocrLabel } from "./ocrLabel";
import {RecoverySteps} from "./RecoverySteps";
import { rankedAttempts, type TimeKey } from "./agentTiming";
import { useEffect, useRef, useState } from "react";
import { checkLabel, matchesCheck } from "./pageComparison";
import { href, type StepFocus } from "../router";
import type { ContractKey, PageRoute, Trace, TraceNode } from "../api/types";
import { hasKey, useI18n } from "../i18n";

export function latestSteps(trace: Trace) {
  const latest = new Map<string, TraceNode>();
  for (const node of trace.nodes) {
    if ((latest.get(node.node_id)?.attempt ?? -1) < node.attempt) latest.set(node.node_id, node);
  }
  return latest;
}

type Limits = NonNullable<TraceNode["quality_summary"]>["limited"];

export function RepairLimits({limits,review}:{limits:Limits;review?:()=>void}) {
  const {t}=useI18n();
  if(!limits)return null;
  const keys=(["agent","job","page","region","deadline"] as const).filter(key=>limits[key]>0);
  if(!keys.length)return null;
  const total=keys.reduce((sum,key)=>sum+limits[key],0);
  return <section className="repair-limits" aria-label={t("ade.limits.title",{n:total})}>
    <header><strong>{t("ade.limits.title",{n:total})}</strong>
      {review && <button type="button" className="link" onClick={review}>{t("ade.review")} →</button>}
    </header>
    <dl>{keys.map(key=><div key={key}><dt>{t(`ade.limits.${key}`)}</dt><dd>{limits[key]}</dd></div>)}</dl>
    <small>{t("ade.limits.detail")}</small>
  </section>;
}

export function AgentFlow({trace, checkFocus, batchId, currentPage, open, reviewPage, reviewable, locateField, onPage, sources, review, reviewPrice, reviewDate, reviewBand, counts, inspect}: {
  checkFocus?: StepFocus; batchId?:string|null; currentPage?:number;
  reviewPage?: (page:number)=>void; reviewable?: Set<number>;
  locateField?:(path:ContractKey)=>void;
  reviewBand?:(path:"amount"|"sign_date",page:number)=>void;
  counts?: Map<number,PageCounts>; inspect?: (page:number,kind:ComparisonKind)=>void;
  trace: Trace; open: (node: TraceNode) => void; onPage: (index: number, gaps?:boolean) => void;
  sources: Set<number>; review?: () => void; reviewPrice?: () => void; reviewDate?: () => void;
}) {
  const {t} = useI18n();
  const [filter, setFilter] = useState<Issue|"any"|"batch"|null>(checkFocus?.check?"batch":null);
  const [metric, setMetric] = useState<TimeKey>("run_ms");
  const ranked = rankedAttempts(trace.nodes, metric);
  const peak = ranked[0];
  const roleName = (n: TraceNode) => {
    if(n.retry) return t("retry.title");
    const role = `ade.${n.stage}`;
    return hasKey(role) ? t(role) : n.node_id;
  };
  const latest = latestSteps(trace);
  const nodes = Array.from(latest.values());
  const readings = new Map<number, NonNullable<TraceNode["recognition_sources"]>>();
  for (const node of nodes) for (const row of node.recognition_sources ?? []) {
    const group = readings.get(row.page_index) ?? [];
    group.push(row);
    readings.set(row.page_index,group);
  }
  const names=useEngineNames();
  const routes=new Map<number,PageRoute>();
  for(const node of nodes) for(const route of node.page_routes??[]) routes.set(route.page_index,route);
  const pairs = Array.from(routes.values()).flatMap(({page_index:a,peer_page:b})=>
    b!==undefined && a<b && routes.get(b)?.peer_page===a ? [[a,b]] : []);
  const verify=latest.get("verify")?.quality_summary;
  const repair=latest.get("repair")?.quality_summary;
  const exitKey = `repair.${repair?.exit_reason}`;
  const pricePages = new Set(repair?.price_pages ?? []);
  const datePages = new Set(repair?.date_pages ?? []);
  const stops = repair?.regional_stops ?? [];
  const pages = latest.get("reconcile")?.page_outcomes ?? [];
  const issues=issuePages(pages,counts,new Set([...pricePages,...datePages,...stops.map(s=>s.page_index)]),routes,readings);
  const check=filter==="batch" ? checkFocus?.check : undefined;
  const active=filter && filter!=="batch" && issues[filter].size ? filter : null;
  const sameAttempt=latest.get("reconcile")?.attempt===checkFocus?.attempt;
  const visible=check ? pages.filter(p=>sameAttempt && matchesCheck(p,check))
    : active ? pages.filter(p=>issues[active].has(p.page_index)) : pages;
  const assigned = nodes.flatMap(n => n.assignment ? [n.assignment.agent] : []);
  if (!assigned.length) return null;
  return <section className="agent-flow" aria-label={t("ade.team")}>
    <header><h3>{t("ade.team")}</h3>
      <span className="meta">{t("ade.counts", {agents: new Set(assigned).size, steps: nodes.length})}</span>
    </header>
    <div className="agent-grid">
      {nodes.map((node, i) => {
        const key = `status.${node.status}`;
        const status = hasKey(key) ? t(key) : node.status;
        return <button type="button" key={node.node_id} onClick={() => open(node)}
          data-state={node.status} title={`${node.assignment?.agent ?? node.node_id} · ${status}`}>
          <span><b>{String(i + 1).padStart(2,"0")}</b>
            {roleName(node)}</span>
          <small>{status}{node.run_ms != null && <> · {node.run_ms} ms</>}</small>
        </button>;
      })}
    </div>
    <AttemptRecovery nodes={trace.nodes} open={open} sources={sources} onPage={onPage}/>
    {trace.events?.some(e=>e.kind==="plan.successor_refused" && e.reason==="insufficient_retry_budget") &&
      <div className="banner warn" role="status">{t("retry.limit")}</div>}
    {nodes.map(node=>node.retry && <button key={node.node_id} type="button" className="retry-link"
      onClick={()=>open(node)}>
      <span>{t("retry.title")} · {t("retry.recovery",{n:node.retry.targets.filter(r=>r.outcome==="recovered").length,total:node.retry.targets.length})}</span>
      <span>{t("retry.detail")} →</span>
    </button>)}
    <section className="agent-times" aria-label={t("ade.timing")}>
      <header><h4>{t("ade.timing")}</h4>
        <div>{(["run_ms","queued_ms"] as const).map(key =>
          <button type="button" key={key} aria-pressed={metric === key}
            onClick={() => setMetric(key)}>{t(`ade.${key}`)}</button>)}</div>
      </header>
      {peak ? <details>
        <summary>{t("ade.longest")} · {roleName(peak.node)} · {peak.ms} ms</summary>
        <small>{t(metric === "run_ms" ? "ade.runHint" : "ade.queueHint")}</small>
        {ranked.map(({node,ms}) => <button type="button" className="time-row"
          key={JSON.stringify([node.node_id,node.attempt])} onClick={() => open(node)}
          title={node.node_id}>
          <span>{roleName(node)} · {t("workbench.attempt")} {node.attempt}</span>
          <i aria-hidden="true"><i style={{width:`${peak.ms ? 100 * ms / peak.ms : 0}%`}}/></i>
          <span>{ms} ms</span>
        </button>)}
      </details> : <small>{t("ade.noTimes")}</small>}
    </section>
    {(verify || repair) && <div className="quality-flow">
      {verify && <button type="button" onClick={()=>open(latest.get("verify")!)}>
        {t("ocr.quality")} <b>{verify.review_candidates??"—"}</b></button>}
      {repair && <button type="button" onClick={()=>open(latest.get("repair")!)}>
        {t("ocr.diagnoses")} <b>{repair.diagnoses??"—"}</b> · {t("ocr.revisits")} <b>{repair.attempts??"—"}</b> · {t("ocr.improved")} <b>{repair.accepted??"—"}</b>
      </button>}
    </div>}
    {repair?.exit_reason && hasKey(exitKey) && <p className="meta">{t("ade.exit")} · {t(exitKey)}</p>}
    <ContractCoverage report={latest.get("extract")?.quality_summary?.contract_coverage} locate={locateField}/>
    <GapCoverage report={repair?.gap_coverage} sources={sources} onPage={onPage}/>
    <RepairLimits limits={repair?.limited} review={review}/>
    {stops.map(stop=><section className="price-route banner warn" key={stop.role+stop.page_index}>
      <strong>{t(stop.role==="amount"?(stop.engine==="E10"?"review.localPrice":"review.band"):(stop.engine==="E10"?"review.localDate":"review.dateBand"))} · {t("ade.incompleteCheck")}</strong>
      <span>{t(`repair.${stop.reason}`)}</span>
      <div>
        <button type="button" disabled={!sources.has(stop.page_index)} onClick={()=>onPage(stop.page_index)}>
          {t("workbench.page",{n:stop.page_index+1})}
        </button>
        {stop.role==="sign_date" && reviewDate && <button type="button" onClick={reviewDate}>{t("ade.openDates")}</button>}
        {stop.role==="amount" && reviewPrice && <button type="button" onClick={reviewPrice}>{t("ade.openAmounts")}</button>}
      </div>
    </section>)}
    {pricePages.size > 0 && <section className="price-route">
      <strong>{t(repair?.price_engine==="E10"?"review.localPrice":"ade.regionReview")}</strong>
      <span>{t("ade.regionHint")}</span>
      <div>{Array.from(pricePages, index =>
        <span className="band-route" key={index}>
          <button type="button" disabled={!sources.has(index)} onClick={()=>onPage(index)}>
            {t("workbench.page",{n:index+1})}
          </button>
          {reviewBand && sources.has(index) && <button type="button" className="link" data-field="amount"
            aria-label={t("ade.reviewPricePage",{n:index+1})}
            onClick={()=>reviewBand("amount",index)}>{t("ade.toEvidence")} →</button>}
        </span>)}
        {reviewPrice && <button type="button" onClick={reviewPrice}>{t("ade.openAmounts")}</button>}
      </div>
    </section>}
    {datePages.size > 0 && <section className="price-route">
      <strong>{t(repair?.date_engine==="E10"?"review.localDate":"review.dateBand")}</strong>
      <span>{t("ade.dateHint")}</span>
      <div>{Array.from(datePages, index =>
        <span className="band-route" key={index}>
          <button type="button" disabled={!sources.has(index)} onClick={()=>onPage(index)}>
            {t("workbench.page",{n:index+1})}
          </button>
          {reviewBand && sources.has(index) && <button type="button" className="link" data-field="sign_date"
            aria-label={t("ade.reviewDatePage",{n:index+1})}
            onClick={()=>reviewBand("sign_date",index)}>{t("ade.toEvidence")} →</button>}
        </span>)}
        {reviewDate && <button type="button" onClick={reviewDate}>{t("ade.openDates")}</button>}
      </div>
    </section>}
    {pairs.length>0 && <section className="ade-page-pairs" aria-label={t("ocr.pairPages")}>
      <header><h4>{t("ocr.pairPages")}</h4><strong>{t("ocr.pairCount",{n:pairs.length})}</strong></header>
      <p>{t("ocr.pairOrder")}</p>
      <div>{pairs.map(group=><div role="group" key={group[0]}>
        {group.map(index=><button type="button" key={index} disabled={!sources.has(index)}
          onClick={()=>onPage(index)}>{t("workbench.page",{n:index+1})}</button>)}
      </div>)}</div>
    </section>}
    {check && <BatchCheckBanner check={check} batchId={batchId} onPage={onPage} clear={()=>setFilter(null)}
      currentPage={currentPage} total={pages.length} matches={visible.map(p=>p.page_index)} sources={sources}/>}
    {pages.length > 0 && <>
      <header><h4>{t("ade.join")}</h4>
        {!check && issues.any.size>0 && <button type="button" aria-pressed={!!active}
          onClick={()=>setFilter(active ? null : "any")}>{active ? t("ade.all") : t("ade.issues",{n:issues.any.size})}</button>}
      </header>
      {!check && issues.any.size>0 && <div className="ade-filters" role="group" aria-label={t("ade.filterPages")}>
        {issueTypes.map(kind=>issues[kind].size>0 && <button key={kind} type="button" data-kind={kind}
          aria-pressed={active===kind} onClick={()=>setFilter(active===kind ? null : kind)}>
          {t(`ade.filter.${kind}`)} <b>{issues[kind].size}</b>
        </button>)}
        <small role="status">{t("ade.filtered",{n:visible.length,total:pages.length})}</small>
      </div>}
      <div className="agent-pages" key={check??active??"all"}>
        {visible.map(p => <div key={p.page_index} data-page={p.page_index} data-current={!!check && currentPage===p.page_index} data-issue={issues.any.has(p.page_index)}>
          <button type="button" className="link" disabled={!sources.has(p.page_index)} onClick={() => onPage(p.page_index)}>
            {t("workbench.page", {n: p.page_index + 1})}
          </button>
          <span>{p.received == null ? "—" : t(p.received ? "ade.received" : "ade.missing")}</span>
          {reviewPage && reviewable?.has(p.page_index) && p.comparison==="conflict" ?
            <button type="button" className="review-page-link"
              aria-label={t("sourceQueue.reviewPage",{n:p.page_index+1})} onClick={()=>reviewPage(p.page_index)}>
              {t("ade.conflict")} ↗
            </button> : <span>{p.comparison ? t(`ade.${p.comparison}`) : "—"}</span>}
          <small>{p.sources == null ? "—" : t("ade.sources", {n:p.sources})}</small>
          {p.read_gap && <strong className="page-read-gap">{t(`batchChecks.gap.${p.read_gap}`)}</strong>}
          {inspect && counts?.has(p.page_index) && <div className="page-compare">
            <small>{t("read.thisVersion")}</small>
            {comparisonKinds.map(kind=>{
              const n=counts.get(p.page_index)?.[kind];
              return n ? <button type="button" key={kind} data-kind={kind}
                aria-label={t("workbench.page",{n:p.page_index+1})+" · "+t(`read.${kind}`)+" · "+n}
                onClick={()=>inspect(p.page_index,kind)}>
                {t(`read.${kind}`)} <b>{n}</b>
              </button> : null;
            })}
          </div>}
          {routes.has(p.page_index) && <RouteEvidence names={names} data={routes.get(p.page_index)!}/>}
          {readings.has(p.page_index) && <div className="ade-origins">{readings.get(p.page_index)?.map((r,i)=>
            <span key={i} data-failed={r.status==="failed"}>{names[r.engine]??ocrLabel(r.engine)}
              {r.scope==="mock" && r.engine!=="FIXTURE" && " · "+t("ocr.fixture")}
              {" · "}{r.status==="failed"?t("status.failed"):r.observations==null?"—":t("ocr.items",{n:r.observations})}
              {r.cache==="hit" && " · "+t("ocr.cached")}
              {r.has_receipt && " · "+t("ade.recorded")}
            </span>)}</div>}
        </div>)}
      </div>
      {review && visible.some(p => p.comparison === "conflict") &&
        <button type="button" onClick={review}>{t("ade.review")}</button>}
      <p className="meta">{t("ade.caution")}</p>
    </>}
  </section>;
}


function BatchCheckBanner({check,batchId,onPage,clear,currentPage,total,matches,sources}:{
  check:NonNullable<StepFocus["check"]>; batchId?:string|null; onPage:(index:number)=>void;
  clear:()=>void; currentPage?:number; total:number; matches:number[]; sources:Set<number>;
}){
  const {t}=useI18n();
  const ref=useRef<HTMLDivElement>(null);
  const opened=useRef(false);
  const available=matches.filter(id=>sources.has(id));
  const first=available[0];
  useEffect(()=>{
    if(opened.current || first===undefined) return;
    opened.current=true;
    onPage(first);
  },[first,onPage]);
  useEffect(()=>{
    ref.current?.focus({preventScroll:true});
    ref.current?.scrollIntoView({block:"center"});
  },[check]);
  const index=currentPage==null?-1:available.indexOf(currentPage);
  function jump(id:number){
    onPage(id);
    ref.current?.parentElement?.querySelector(`.agent-pages [data-page="${id}"]`)?.scrollIntoView({block:"nearest"});
  }
  return <div className="batch-check-focus" tabIndex={-1} ref={ref}>
    <strong>{t(checkLabel(check))} · {matches.length} / {total}</strong>
    {batchId && <a href={href({name:"jobs",batchId,check})}>{t("batchChecks.back")}</a>}
    <button type="button" onClick={clear}>{t("ade.all")}</button>
    {!matches.length ? <span role="status">{t("batchChecks.changed")}</span> : <>
      {available.length<matches.length && <span role="status">{t("batchChecks.noSource",{n:matches.length-available.length})}</span>}
      {available.length>1 && <div>
        <button type="button" disabled={index<=0} onClick={()=>jump(available[index-1]!)}>← {t("batchChecks.prev")}</button>
        <span aria-live="polite">{index<0?"—":t("workbench.page",{n:available[index]!+1})}</span>
        <button type="button" disabled={index===available.length-1} onClick={()=>jump(available[index+1]!)}>{t("batchChecks.next")} →</button>
      </div>}
    </>}
  </div>;
}


function RouteEvidence({data:r,names}:{data:PageRoute;names:Record<string,string>}){
  const {t}=useI18n();
  const s=r.stats;
  const recovery=r.local_route?.recovery;
  return <details className="route-analysis">
    <summary>{t(`ocr.route.${r.strategy}`)} · {r.dpi?`${r.dpi} DPI`:`${r.width_px} × ${r.height_px} px`}
      {recovery && <span className="reserve-status" data-outcome={recovery.outcome}>
        {t(`ocr.reserve.${recovery.outcome}`)}</span>}
    </summary>
    <dl>
      <dt>{t("ocr.selected")}</dt>
      <dd>{r.strategy==="native"?t("ocr.layer"):(recovery?r.selected.slice(0,1):r.selected).map(id=>names[id]??ocrLabel(id)).join(" + ")||"—"}
        {r.capability_fallback && <small> · {t(r.local_route && r.strategy==="table"?"ocr.gridFallback":"ocr.fallback")}</small>}</dd>
      {r.local_route && <><dt>{t("ocr.cpuWhy")}</dt>
        <dd className="cpu-routing">{t(`ocr.cpuChoice.${r.local_route.reason}`)}
          <small>{t("ocr.cpuBudget",{n:r.local_route.scheduled,k:r.local_route.limit})}</small>
        </dd></>}
      {recovery && <><dt>{t("ocr.reserve")}</dt><dd className="reserve-details">
        {t(`ocr.reserveCause.${recovery.cause}`)}
        <strong>{names[recovery.engine]??recovery.engine} · {t(`ocr.reserve.${recovery.outcome}`)}</strong>
      </dd></>}
      {!!r.skipped?.length && <>
        <dt>{t("ade.notSelected")}</dt>
        <dd className="route-skips">{r.skipped.map(row=><div key={row.engine}>
          <strong>{names[row.engine]??ocrLabel(row.engine)}</strong> · {t(`ade.skip.${row.reason}`)}
        </div>)}</dd>
      </>}
      {r.deskew&&<><dt>{t("scan.title")}</dt><dd>{r.deskew.angle_ccw
        ? t(r.deskew.angle_ccw>0?"scan.ccw":"scan.cw",{n:Math.abs(r.deskew.angle_ccw)})
        : t(`scan.${r.deskew.reason}`)}{r.deskew.grids>0 && " · "+t("scan.grid",{n:r.deskew.grids})}</dd></>}
      {r.deskew?.recovery&&<><dt>{t("scanRecovery.title")}</dt>
        <dd><RecoverySteps report={r.deskew}/></dd></>}
      {r.language&&<><dt>{t("script.page")}</dt><dd>{t(`script.${r.language}`)} · {t(r.manual_language?"script.manual":r.script?"script.auto":"script.fixed")}</dd></>}
      {r.script&&<><dt>{t("script.why")}</dt><dd className="script-evidence">{t(`script.${r.script.reason}`)}
        <small>{t("script.metrics",{v:r.script.votes,n:r.script.components,w:r.script.wide,r:r.script.bands})}</small></dd></>}
      <dt>{t("ocr.layer")}</dt><dd>{r.layer_truncated?t("ocr.layer.truncated"):r.layer?t(`ocr.layer.${r.layer}`):"—"}{!r.layer_enabled && " · "+t("ocr.disabled")}</dd>
      <dt>{t("ocr.current")}</dt><dd>{r.width_px} × {r.height_px} px {r.dpi && r.requested_dpi!==r.dpi && ` · ${r.requested_dpi} → ${r.dpi} DPI`}</dd>
      <dt>{t("ocr.layout")}</dt><dd>{t(`ocr.content.${r.content}`)} · {t("ocr.tables")} {s.grid_count??"—"} · {t("ocr.regions")} {s.ink_count??"—"}</dd>
      <dt>{t("ocr.ink")}</dt><dd>{s.ink==null?"—":(s.ink*100).toFixed(2)+"%"} · {t("ocr.height")} {s.median_ink_height==null?"—":s.median_ink_height+" px"}</dd>
      <dt>{t("ocr.imageChecks")}</dt><dd>{s.contrast??"—"} / {s.edge_variance??"—"}</dd>
    </dl>
  </details>;
}

export function RetrySummary({node,onPage,sources}:{node:TraceNode;onPage:(index:number)=>void;sources:Set<number>}) {
  const {t}=useI18n();
  const retry=node.retry;
  if(!retry) return null;
  return <section className="retry-summary" aria-label={t("retry.title")}>
    <header>
      <span>{t("retry.dispatches")} <b>{retry.dispatches}</b></span>
      <span>{t("retry.budget")} <b>{retry.reserved_units} / {node.assignment?.budget_units??"—"}</b></span>
    </header>
    <p>{t("retry.description")}</p>
    <div>{retry.targets.map(target=><div className="retry-row" key={target.page_index+":"+target.engine}>
      <button type="button" disabled={!sources.has(target.page_index)} onClick={()=>onPage(target.page_index)}>
        {t("workbench.page",{n:target.page_index+1})}
      </button>
      <span>{target.engine==="FIXTURE"?t("ocr.fixture"):ocrLabel(target.engine)}
        <small>{t(`retry.${target.reason}`)}</small></span>
      <b data-outcome={target.outcome}>{t(`retry.${target.outcome}`)}</b>
    </div>)}</div>
  </section>;
}
