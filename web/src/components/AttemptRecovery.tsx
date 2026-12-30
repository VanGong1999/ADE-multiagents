import type { TraceNode } from "../api/types";
import { hasKey, useI18n } from "../i18n";

export function AttemptRecovery({nodes, open, sources, onPage}: {
  nodes: TraceNode[];
  open: (node: TraceNode) => void;
  sources: Set<number>;
  onPage: (index: number) => void;
}) {
  const {t}=useI18n();
  return <>{nodes.map(current=>{
    const recovery=current.takeover;
    if (!recovery) return null;
    const previous=nodes.find(n=>n.node_id===current.node_id && n.attempt===recovery.from_attempt);
    if (!previous) return null;
    const stageKey=`ade.${current.stage}`;
    const statusKey=`status.${current.status}`;
    const title=current.retry ? t("retry.title") : hasKey(stageKey) ? t(stageKey) : current.node_id;
    const status=hasKey(statusKey) ? t(statusKey) : current.status;
    return <section key={current.node_id+":"+current.attempt} className="ade-takeover" aria-label={t("takeover.title")}>
      <header><h4>{t("takeover.title")}</h4><span>{title}</span></header>
      <div className="attempt-transition">
        <button type="button" onClick={()=>open(previous)}>
          <small>{t("takeover.attempt",{n:previous.attempt})}</small>
          <b>{t("takeover.expired")}</b>
        </button>
        <span aria-hidden="true">→</span>
        <button type="button" onClick={()=>open(current)} data-state={current.status}>
          <small>{t("takeover.attempt",{n:current.attempt})}</small><b>{status}</b>
        </button>
      </div>
      <dl>{(["reused","sent","blocked","late_ignored"] as const).map(k=>
        <div key={k}><dt>{t(`takeover.${k}`)}</dt><dd>{recovery[k]}</dd></div>)}</dl>
      {recovery.pages.length>0 && <div className="takeover-pages">
        {recovery.pages.map(row=><button type="button" key={row.page_index+":"+row.engine}
          disabled={!sources.has(row.page_index)} onClick={()=>onPage(row.page_index)} data-action={row.action}>
          <strong>{t("workbench.page",{n:row.page_index+1})}</strong>
          <span>{row.engine==="FIXTURE"?t("ocr.fixture"):row.engine}</span>
          <b>{t(`takeover.page.${row.action}`)}</b>
        </button>)}
      </div>}
      <small>{t(recovery.blocked ? "takeover.hold" : "takeover.note")}</small>
    </section>;
  })}</>;
}
