import { get } from "../api/client";
import type { Engine, JobList, ReviewRow } from "../api/types";
import { BrandMark, Icon, type IconName } from "../components/Icon";
import { Empty, ErrorBanner, Loading, Status, useAsync } from "../components/common";
import { useI18n } from "../i18n";
import type { MessageKey } from "../i18n/messages";
import { href } from "../router";
import { useSession } from "../session";

export default function Overview() {
  const { t, dateTime, number } = useI18n();
  const { can } = useSession();
  const jobs = useAsync((s) => get<JobList>("/api/v1/jobs?limit=20", s).then((r) => r.data), []);
  const engines = useAsync((s) => get<{ engines: Engine[] }>("/api/v1/engines", s).then((r) => r.data.engines), []);
  const reviews = useAsync((s) => can("reviews:read") ? get<{ reviews: ReviewRow[]; next_cursor: string | null }>("/api/v1/reviews?status=open&limit=500", s).then((r) => r.data) : Promise.resolve(null), [can]);
  const rows = jobs.data?.jobs ?? [];
  const counts: Record<string, number> = {};
  for (const j of rows) counts[j.status] = (counts[j.status] ?? 0) + 1;
  const active = (counts.queued ?? 0) + (counts.running ?? 0) + (counts.cancelling ?? 0);
  const attention = (counts.partial ?? 0) + (counts.failed ?? 0);
  const available = (engines.data ?? []).filter((e) => e.enabled_in_profile && e.dispatchable && e.provider_loaded);
  const inactive = (engines.data ?? []).filter(e=> !available.includes(e));
  const metrics: { label: MessageKey; help: MessageKey; value: number | null; icon: IconName; tone: string; route: "jobs" | "reviews" }[] = [
    { label: "overview.active", help: "overview.activeHint", value: jobs.data ? active : null, icon: "clock", tone: "info", route: "jobs" },
    { label: "overview.complete", help: "overview.completeHint", value: jobs.data ? counts.succeeded ?? 0 : null, icon: "check", tone: "ok", route: "jobs" },
    { label: "overview.attention", help: "overview.attentionHint", value: jobs.data ? attention : null, icon: "alert", tone: "warn", route: "jobs" },
    ...(can("reviews:read") ? [{ label: "overview.reviewsOpen" as const, help: "overview.reviewHint" as const, value: reviews.data?.reviews.length ?? null, icon: "reviews" as const, tone: "accent", route: "reviews" as const }] : []),
  ];
  const refresh = () => { jobs.reload(); engines.reload(); reviews.reload(); };
  return (
    <div className="overview-page">
      <div className="page-heading"><div><div className="eyebrow">DOCUMENT OPERATIONS</div><h1>{t("overview.title")}</h1><p>{t("overview.subtitle")}</p></div><div className="toolbar"><button type="button" onClick={refresh} aria-label={t("overview.refresh")} title={t("overview.refresh")}><Icon name="refresh" size={16}/></button>{can("jobs:create") ? <a className="button primary" href={href({ name: "upload" })}><Icon name="upload" size={16}/>{t("upload.title")}</a> : null}</div></div>
      {jobs.error ? <ErrorBanner error={jobs.error} onRetry={jobs.reload}/> : null}
      <div className="metrics-grid" data-testid="overview-metrics">{metrics.map((m) => <a className={`metric-card ${m.tone}`} key={m.label} href={href({ name: m.route })}><div className="metric-top"><span>{t(m.label)}</span><span className="metric-icon"><Icon name={m.icon} size={18}/></span></div><strong className="metric-value num">{m.value === null ? "—" : number(m.value)}{m.route === "reviews" && reviews.data?.next_cursor ? "+" : ""}</strong><div className="metric-bottom"><span>{t(m.help)}</span><Icon name="arrow" size={14}/></div></a>)}</div>
      <p className="scope-note meta"><Icon name="layers" size={13}/>{t("overview.scope", { n: rows.length })}</p>
      <div className="dashboard-grid">
        <div className="dashboard-main">
          <section className="panel section-panel" aria-labelledby="ov-jobs"><div className="section-heading"><div><h2 id="ov-jobs">{t("overview.jobs")}</h2><span className="meta">{t("overview.distributionHint")}</span></div><a className="text-action" href={href({ name: "jobs" })}>{t("overview.viewAll")}<Icon name="arrow" size={14}/></a></div>
            {jobs.loading && !jobs.data ? <Loading/> : null}
            {jobs.data && !rows.length ? <Empty>{t("overview.noJobs")}</Empty> : null}
            {rows.length ? <div className="table-scroll"><table className="data overview-jobs"><thead><tr><th>{t("jobs.document")}</th><th>{t("jobs.status")}</th><th>{t("jobs.mode")}</th><th>{t("jobs.created")}</th><th><span className="sr-only">{t("jobs.open")}</span></th></tr></thead><tbody>{rows.slice(0, 8).map((j) => <tr key={j.job_id}><td><div className="document-cell"><span className="file-icon"><Icon name="file" size={18}/></span><div><a className="mono document-id" title={j.document_id} href={href({ name: "workbench", jobId: j.job_id })}>{j.document_id}</a><span className="meta mono job-id" title={j.job_id}>{j.job_id}</span></div></div></td><td><Status value={j.status}/></td><td><span className="mode-tag">{j.profile}</span></td><td className="num meta">{dateTime(j.created_at)}</td><td><a className="row-open" href={href({ name: "workbench", jobId: j.job_id })} aria-label={`${t("jobs.open")} ${j.job_id}`}><Icon name="arrow" size={16}/></a></td></tr>)}</tbody></table></div> : null}
          </section>
          <section className="panel section-panel" aria-labelledby="ov-priority"><div className="section-heading"><h2 id="ov-priority">{t("overview.openQuestions")}</h2><span className="count-pill num">{number(attention)}</span></div>{jobs.data ? attention ? <div className="attention-list">{rows.filter((j) => ["partial", "failed"].includes(j.status)).slice(0, 4).map((j) => <a href={href({ name: "workbench", jobId: j.job_id })} key={j.job_id}><Icon name="alert" size={17}/><div><strong className="mono">{j.document_id}</strong><span className="meta mono">{j.error_code ?? j.status}</span></div><Status value={j.status}/><Icon name="chevron" size={15}/></a>)}</div> : <div className="quiet-state"><span className="quiet-check"><Icon name="check"/></span><span>{t("overview.noIssues")}</span></div> : <Loading/>}</section>
        </div>
        <div className="dashboard-aside">
          {can("jobs:create") ? <section className="start-panel"><div className="start-panel-mark"><BrandMark/><span className="eyebrow">OMNIOCR HUB</span></div><h2>{t("overview.quickStart")}</h2><p>{t("overview.quickStartHint")}</p><a className="button" href={href({ name: "upload" })}>{t("upload.title")}<Icon name="arrow" size={16}/></a></section> : null}
          <section className="panel section-panel" aria-labelledby="ov-eng"><div className="section-heading"><h2 id="ov-eng">{t("overview.engines")}</h2><span className="count-pill num">{engines.data ? available.filter(e=>e.kind!=="fixture").length : "—"}</span></div><p className="meta capability-caption">{t("overview.capabilities")}</p>{engines.error ? <ErrorBanner error={engines.error} onRetry={engines.reload}/> : null}{engines.loading && !engines.data ? <Loading/> : null}{engines.data && !available.length ? <Empty>{t("overview.noEngines")}</Empty> : null}<div className="engine-list">{available.map((e) => <div className="engine-item" key={e.id}><span className="engine-symbol"><Icon name="layers" size={18}/></span><div><strong>{e.name}</strong><span className="meta"><span className="mono">{e.id}</span> · {e.id === "FIXTURE" ? t("overview.mock") : t("ocr.loaded")}{e.default && " · "+t("ocr.default")}</span></div><span className={`engine-state ${e.dispatchable ? "ready" : "unavailable"}`} title={e.dispatchable ? t("overview.ready") : t("overview.unavailable")}><span/>{e.dispatchable ? t("overview.ready") : t("overview.unavailable")}</span></div>)}</div>
            <div className="registry"><p className="meta">{t("ocr.separate")}</p>
              {inactive.length>0 && <details><summary>{t("ocr.inactive",{n:inactive.length})}</summary>
                {inactive.map(e=><div key={e.id}><span>{e.name}</span><small>{e.status==="unverified"?t("ocr.unverified"):t("ocr.disabled")}</small></div>)}
              </details>}
            </div></section>
          <section className="panel section-panel" aria-labelledby="ov-outcomes"><div className="section-heading"><h2 id="ov-outcomes">{t("overview.distribution")}</h2></div><div className="outcome-chart" aria-hidden="true">{Object.entries(counts).map(([status, n]) => <span key={status} className={`outcome-segment ${status}`} style={{ flex: n }}/>)}</div><div className="outcome-legend">{Object.entries(counts).map(([status, n]) => <div key={status}><Status value={status}/><strong className="num">{number(n)}</strong></div>)}</div>{!rows.length ? <div className="empty">{t("state.empty")}</div> : null}</section>
        </div>
      </div>
    </div>
  );
}
