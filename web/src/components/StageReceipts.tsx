import { useState } from "react";
import { get } from "../api/client";
import type { TraceNode } from "../api/types";
import { hasKey, useI18n } from "../i18n";
import { ErrorBanner, Loading, useAsync } from "./common";

const axes = ["request_bytes","tokens_upper_bound","images","image_bytes"] as const;
type Limits = Record<typeof axes[number], number | null>;
interface Snapshot {
  kinds: Record<string, number>;
  usage: Limits;
  limits: Limits;
  checkpoint: {kept: number | null; pointers: number | null} | null;
  resume: {from_attempt: number | null; restored: number | null; missing: number | null;
    not_rehydratable: number | null} | null;
}

interface OperatorTrace {
  tool_calls: {
    node_id: string; attempt: number; tool: string; decision: "allow" | "deny"; reason: string | null;
  }[];
  context_manifests: {
    context?: Snapshot | null; manifest_id: string; node_id: string; attempt?: number | null; digest: string;
    authorized?: number | null; selected?: number | null; materialized: number | null; omitted: number | null;
  }[];
  invocations: {
    delivery?: string; materialized_refs?: string[]; reason?: string | null;
    invocation_id: string; node_id: string; attempt: number; tool: string;
    provider: string | null; state: string; billable_units: number | null; wire_digest: string | null;
  }[];
}

export function StageReceipts({ jobId, node }: { jobId: string; node: TraceNode }) {
  const { t } = useI18n();
  const [chosen, choose] = useState<string>();
  const label = (value:string) => {
    const key = `stageReceipts.${value}`;
    return hasKey(key) ? t(key) : value;
  };
  const trace = useAsync(signal => get<OperatorTrace>(
    `/api/v1/jobs/${encodeURIComponent(jobId)}/trace?detail=operator`, signal,
  ).then(r => r.data), [jobId, node.node_id, node.attempt, node.status]);
  if (trace.error) return <ErrorBanner error={trace.error} onRetry={trace.reload}/>;
  if (trace.loading || !trace.data) return <Loading/>;
  const manifests = trace.data.context_manifests.filter(m => m.node_id === node.node_id &&
    (m.attempt != null ? m.attempt === node.attempt : node.context_manifest_ids?.includes(m.manifest_id)));
  const checks = trace.data.tool_calls.filter(c => c.node_id === node.node_id && c.attempt === node.attempt);
  const calls = trace.data.invocations.filter(c => c.node_id === node.node_id && c.attempt === node.attempt);
  const newest = manifests.slice().reverse();
  const snapshot = newest.find(m=>m.manifest_id===chosen) ?? newest[0];
  return <div className="ade-receipts">
    {manifests.length > 0 && <div className="table-scroll"><table className="data" aria-label={t("stageReceipts.inputs")}>
      <thead><tr>{(["inputs", "authorized", "selected", "actual", "omitted"] as const).map(key =>
        <th key={key}>{t(`stageReceipts.${key}`)}</th>)}</tr></thead>
      <tbody>{newest.map((m,i) => <tr key={m.manifest_id} data-current={m===snapshot}>
        <th scope="row"><button type="button" className="link" title={m.digest} aria-label={t("stageReceipts.detail")+" "+(newest.length-i)} aria-pressed={m===snapshot}
          onClick={()=>choose(m.manifest_id)}><code>{newest.length-i} · {m.digest.slice(0, 6)}</code></button></th>
        <td>{m.authorized ?? "—"}</td><td>{m.selected ?? "—"}</td><td>{m.materialized ?? "—"}</td><td>{m.omitted ?? "—"}</td></tr>)}</tbody>
    </table></div>}
    {snapshot?.context && <ContextUsage data={snapshot.context}/>}
    {calls.length > 0 && <section className="receipt-calls" aria-label={t("stageReceipts.calls")}>
      <h5>{t("stageReceipts.calls")} · {calls.length}</h5>
      {calls.some(c=>c.state==="unknown_delivery"||c.reason?.startsWith("UNKNOWN_DELIVERY")) &&
        <p className="receipt-stop">{t("stageReceipts.pause")}</p>}
      {calls.map(c => <article key={c.invocation_id}>
        <header><strong>{c.provider || c.tool}</strong>
          <span data-alert={["failed","blocked","unknown_delivery"].includes(c.state)}>
            {c.state==="reused" ? label(c.state) : c.delivery==="cache" ? label("cache")
              : [c.delivery && label(c.delivery),label(c.state)].filter(Boolean).join(" · ")}
          </span></header>
        <div className="meta"><code>{c.tool}</code>
          {c.materialized_refs && <span>{t("stageReceipts.refs",{n:c.materialized_refs.length})}</span>}
          <span>{t("stageReceipts.units")} {c.billable_units ?? "—"}</span></div>
        {c.wire_digest && <div className="meta">{t("stageReceipts.wire")}
          <code title={c.wire_digest}>{c.wire_digest.slice(0,16)}</code></div>}
        {c.reason && c.state!=="reused" && <code>{c.reason}</code>}
      </article>)}
    </section>}
    {checks.length > 0 && <details className="agent-broker" open={checks.some(c => c.decision === "deny")}>
      <summary>{t("ade.broker")} · {checks.length}</summary>
      {checks.map((check, i) => <div key={i} data-denied={check.decision === "deny"}>
        <code>{check.tool}</code><span>{t(`ade.${check.decision}`)}{check.decision === "deny" && check.reason && <> · {check.reason}</>}</span>
      </div>)}
    </details>}
    {!checks.length && !calls.length && !manifests.length && <p className="meta">{t("stageReceipts.empty")}</p>}
  </div>;
}

function ContextUsage({data}:{data:Snapshot}) {
  const { t, number } = useI18n();
  const amount = (n:number|null,bytes:boolean)=>{
    if(n==null) return "—";
    if(!bytes) return number(n);
    const unit=n>=1048576 ? 2 : n>=1024 ? 1 : 0;
    return number(Math.round(n*10/1024**unit)/10)+" "+["B","KiB","MiB"][unit];
  };
  const {resume,checkpoint}=data;
  return <section className="context-usage" aria-label={t("stageReceipts.budget")}>
    <header><strong>{t("stageReceipts.budget")}</strong>
      {Object.entries(data.kinds).map(([k,n])=>{
        const key=`stageReceipts.${k}`;
        return <span key={k}>{t(hasKey(key)?key:"stageReceipts.other")} × {number(n)}</span>;
      })}
    </header>
    {axes.map(axis=>{
      const used=data.usage[axis], limit=data.limits[axis], bytes=axis.endsWith("_bytes");
      const name=t(`stageReceipts.${axis}`);
      return <div className="receipt-axis" key={axis}>
        <span>{name}</span>
        {used!=null && limit!=null && limit>0
          ? <meter min={0} max={limit} value={used} aria-label={name}/> : <span/>}
        <span title={used!=null && limit!=null ? used+" / "+limit:undefined}>{amount(used,bytes)} / {amount(limit,bytes)}</span>
      </div>;
    })}
    {checkpoint && <p>{t("stageReceipts.checkpoint",{kept:checkpoint.kept??"—",pointers:checkpoint.pointers??"—"})}</p>}
    {resume && <p className={resume.missing?"receipt-stop":undefined}>{t("stageReceipts.resume",{
      n:resume.from_attempt??"—",ok:resume.restored??"—",lost:resume.missing??"—",skip:resume.not_rehydratable??"—",
    })}</p>}
    <small>{t("stageReceipts.help")}</small>
  </section>;
}
