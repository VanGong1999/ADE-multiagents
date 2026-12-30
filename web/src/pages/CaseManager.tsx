import { useEffect, useState } from "react";
import { ApiError, get, post, qs } from "../api/client";
import { Empty, ErrorBanner, Loading, Status, useAsync } from "../components/common";
import { useI18n } from "../i18n";
import { useStudio } from "../i18n/useStudio";
import { useSession } from "../session";
type CaseState = "collected" | "reproduced" | "attributed" | "fixture_written" | "proposed" | "rerun_passed" | "approved" | "enabled" | "rolled_back" | "rejected";
interface CaseRecord {
    id: string;
    task_bucket: string;
    source_kind: string;
    source_group: string;
    symptom: string;
    root_cause: string | null;
    evidence_version: string | null;
    expected_behavior: string | null;
    trace_ref: string | null;
    fixture_ref: string | null;
    review_ref: string | null;
    candidate_fix: Record<string, unknown> | null;
    change_target: string | null;
    status: CaseState;
    duplicates: number;
    reusable: boolean;
    retention_days_left: number;
    version: number;
    etag: string;
    history: {
        status: CaseState;
        by: string;
        at: string;
        reason?: string;
        scope?: string;
    }[];
}
const FLOW: Record<CaseState, CaseState[]> = { collected: ["reproduced", "rejected"], reproduced: ["attributed", "rejected"], attributed: ["fixture_written", "rejected"], fixture_written: ["proposed", "rejected"], proposed: ["rerun_passed", "rejected"], rerun_passed: ["approved", "rejected"], approved: ["enabled"], enabled: ["rolled_back"], rolled_back: [], rejected: [] };
const APPROVAL = new Set<CaseState>(["approved", "enabled", "rolled_back"]);
const CODE = /^[A-Z][A-Z0-9_]{1,63}$/;
const REF = /^[a-z][a-z0-9_.-]{1,79}@[0-9]{1,4}$/;
export default function CaseManager() {
    const { t, dateTime } = useI18n();
    const st = useStudio();
    const { me, can } = useSession();
    const [filter, setFilter] = useState("");
    const [query, setQuery] = useState("");
    const [page, setPage] = useState(0);
    const list = useAsync(s => get<{
        cases: CaseRecord[];
    }>(`/api/v1/cases${qs({ status: filter })}`, s).then(r => r.data.cases), [filter]);
    const [selected, setSelected] = useState<string | null>(null);
    const item = list.data?.find(r => r.id === selected);
    const [error, setError] = useState<unknown>(null);
    const [busy, setBusy] = useState(false);
    const [create, setCreate] = useState(false);
    const [proposals, setProposals] = useState<unknown>(null);
    const [bucket, setBucket] = useState("");
    const [kind, setKind] = useState("rule_diagnosis");
    const [group, setGroup] = useState("");
    const [symptom, setSymptom] = useState("");
    const [expected, setExpected] = useState("");
    const [next, setNext] = useState<CaseState | "">("");
    const [trace, setTrace] = useState("");
    const [root, setRoot] = useState("");
    const [fixture, setFixture] = useState("");
    const [fixTarget, setFixTarget] = useState("skill");
    const [fixRef, setFixRef] = useState("");
    const [summary, setSummary] = useState("");
    const [reason, setReason] = useState("");
    const [scope, setScope] = useState("shadow");
    const [before, setBefore] = useState(false);
    const [after, setAfter] = useState(false);
    const allowed = item ? FLOW[item.status].filter(to => can(APPROVAL.has(to) ? "cases:approve" : "cases:write") && (to !== "approved" || !item.history.some(h => h.by === me?.principal_id))) : [];
    useEffect(() => { setNext(allowed[0] ?? ""); setTrace(""); setRoot(""); setFixture(""); setFixRef(""); setSummary(""); setReason(""); setBefore(false); setAfter(false); }, [item?.id, item?.version]);
    const rows = (list.data ?? []).filter(r => !query || [r.id, r.task_bucket, r.symptom, r.source_group, r.root_cause].join(" ").toLowerCase().includes(query.toLowerCase()));
    const pages = Math.max(1, Math.ceil(rows.length / 20));
    const safePage = Math.min(page, pages - 1);
    const shown = rows.slice(safePage * 20, (safePage + 1) * 20);
    const run = async (fn: () => Promise<void>) => { if (busy)
        return; setBusy(true); setError(null); try {
        await fn();
    }
    catch (e) {
        setError(e);
        if (e instanceof ApiError && e.status === 412)
            list.reload();
    }
    finally {
        setBusy(false);
    } };
    const collect = () => run(async () => { const r = await post<CaseRecord>("/api/v1/cases", { task_bucket: bucket, source_kind: kind, source_group: group, symptom, ...(expected.trim() ? { expected_behavior: expected.trim() } : {}) }); setSelected(r.data.id); setCreate(false); setFilter(""); list.reload(); });
    const valid = !!next && allowed.includes(next) && (next === "reproduced" ? !!trace.trim() : next === "attributed" ? CODE.test(root) : next === "fixture_written" ? REF.test(fixture) : next === "proposed" ? REF.test(fixRef) && summary.trim().length > 0 : next === "rerun_passed" ? before && after : next === "rejected" || next === "rolled_back" ? CODE.test(reason) : true);
    const advance = () => run(async () => { if (!item || !next || !valid)
        return; const body: Record<string, unknown> = { to: next }; if (next === "reproduced")
        body.trace_ref = trace.trim(); if (next === "attributed")
        body.root_cause = root; if (next === "fixture_written")
        body.fixture_ref = fixture; if (next === "proposed")
        body.candidate_fix = { target: fixTarget, ref: fixRef, summary: summary.trim() }; if (next === "rerun_passed")
        body.rerun = { fixture_ref: item.fixture_ref, before: "fail", after: "pass" }; if (next === "enabled")
        body.scope = scope; if (next === "rejected" || next === "rolled_back")
        body.reason = reason; await post(`/api/v1/cases/${item.id}/transitions`, body, { ifMatch: item.etag }); list.reload(); });
    return <><div className="toolbar"><input className="studio-filter" aria-label={st("studio.search")} placeholder={st("studio.search")} value={query} onChange={e => { setQuery(e.target.value); setPage(0); }}/><select aria-label={st("studio.filter")} value={filter} onChange={e => { setFilter(e.target.value); setSelected(null); setPage(0); }}><option value="">{st("studio.allStatuses")}</option>{Object.keys(FLOW).map(s => <option key={s} value={s}>{s}</option>)}</select><button type="button" disabled={busy || list.loading} onClick={list.reload}>{st("studio.refresh")}</button>{can("cases:write") ? <button type="button" onClick={() => setCreate(v => !v)}>{st("studio.collect")}</button> : null}{can("cases:consolidate") ? <button type="button" disabled={busy} onClick={() => void run(async () => setProposals((await post("/api/v1/cases/consolidate")).data))}>{st("studio.consolidate")}</button> : null}</div>
  {error ? <ErrorBanner error={error}/> : null}{list.error ? <ErrorBanner error={list.error} onRetry={list.reload}/> : null}{list.loading && !list.data ? <Loading /> : null}
  {create ? <form className="studio-form" onSubmit={e => { e.preventDefault(); void collect(); }}><div className="studio-detail-grid"><div><label htmlFor="case-bucket">{st("studio.taskBucket")}</label><input required id="case-bucket" value={bucket} maxLength={64} pattern={CODE.source} onChange={e => setBucket(e.target.value)}/><label htmlFor="case-kind">{st("studio.sourceKind")}</label><select id="case-kind" value={kind} onChange={e => setKind(e.target.value)}>{["review_feedback", "rule_diagnosis", "authorized_shadow", "sampled_audit"].map(k => <option key={k} value={k}>{k}</option>)}</select><label htmlFor="case-group">{st("studio.sourceGroup")}</label><input id="case-group" required maxLength={64} pattern="(eval:)?[a-z0-9][a-z0-9_.\-]{0,62}" value={group} onChange={e => setGroup(e.target.value)}/></div><div><label htmlFor="case-symptom">{st("studio.symptom")}</label><input id="case-symptom" required value={symptom} maxLength={64} pattern={CODE.source} onChange={e => setSymptom(e.target.value)}/><label htmlFor="case-expected">{st("studio.expected")}</label><textarea id="case-expected" value={expected} maxLength={300} onChange={e => setExpected(e.target.value)}/></div></div><div className="studio-actions"><button type="submit" className="primary" disabled={busy || !CODE.test(bucket) || !CODE.test(symptom) || !group}>{st("studio.collect")}</button><button type="button" onClick={() => setCreate(false)}>{t("common.cancel")}</button></div></form> : null}
  <div className="studio-detail-grid"><section><div className="studio-table-wrap"><table className="data" aria-label={st("studio.cases")}><thead><tr><th>ID</th><th>{st("studio.taskBucket")}</th><th>{st("studio.symptom")}</th><th>{t("graph.status")}</th></tr></thead><tbody>{shown.map(r => <tr key={r.id} aria-selected={selected === r.id}><td><button type="button" className="link mono" onClick={() => { setSelected(r.id); setError(null); }}>{r.id}</button></td><td>{r.task_bucket}</td><td>{r.symptom}</td><td><Status value={r.status}/></td></tr>)}</tbody></table></div>{!list.loading && shown.length === 0 ? <Empty /> : null}<div className="toolbar"><button type="button" disabled={safePage === 0} onClick={() => setPage(safePage - 1)}>{t("common.prev")}</button><span className="num">{safePage + 1} / {pages} · {rows.length}</span><button type="button" disabled={safePage + 1 >= pages} onClick={() => setPage(safePage + 1)}>{t("common.next")}</button></div></section>
  {item ? <section className="studio-form" aria-label={st("studio.caseDetails")}><h2 className="mono">{item.id}</h2><div className="toolbar"><span className="studio-badge">{item.reusable ? st("studio.reusable") : st("studio.notReusable")}</span><span className="meta">{st("studio.retention", { n: item.retention_days_left })}</span><span className="meta">v{item.version} · +{item.duplicates}</span></div><dl className="studio-metadata"><dt>{st("studio.sourceKind")}</dt><dd>{item.source_kind}</dd><dt>{st("studio.sourceGroup")}</dt><dd>{item.source_group}</dd><dt>{st("studio.expected")}</dt><dd>{item.expected_behavior ?? "—"}</dd><dt>{st("studio.rootCause")}</dt><dd>{item.root_cause ?? "—"}</dd><dt>{st("studio.trace")}</dt><dd>{item.trace_ref && can("jobs:read") ? <a href={`#/jobs/${item.trace_ref}`} className="mono">{item.trace_ref}</a> : item.trace_ref ?? "—"}</dd><dt>{st("studio.evidence")}</dt><dd>{item.evidence_version ?? "—"}</dd><dt>{st("studio.fixture")}</dt><dd className="mono">{item.fixture_ref ?? "—"}</dd><dt>{st("studio.fixTarget")}</dt><dd>{item.change_target ?? "—"}</dd></dl>{item.candidate_fix ? <pre className="json">{JSON.stringify(item.candidate_fix, null, 2)}</pre> : null}
    <table className="data studio-history" aria-label={st("studio.history")}><thead><tr><th>{t("graph.status")}</th><th>{st("studio.principal")}</th><th>{t("jobs.created")}</th></tr></thead><tbody>{item.history.map((h, i) => <tr key={i}><td><Status value={h.status}/>{h.reason ? <span className="meta"> · {h.reason}</span> : null}{h.scope ? <span className="meta"> · {h.scope}</span> : null}</td><td className="mono">{h.by}</td><td>{dateTime(h.at)}</td></tr>)}</tbody></table>
    {allowed.length > 0 ? <form onSubmit={e => { e.preventDefault(); void advance(); }}><label htmlFor="case-next">{st("studio.next")}</label><select id="case-next" value={next} onChange={e => setNext(e.target.value as CaseState)}>{allowed.map(s => <option key={s} value={s}>{s}</option>)}</select>
    {next === "reproduced" ? <><label htmlFor="case-trace">{st("studio.trace")}</label><input id="case-trace" value={trace} maxLength={40} required onChange={e => setTrace(e.target.value)}/></> : null}
    {next === "attributed" ? <><label htmlFor="case-root">{st("studio.rootCause")}</label><input id="case-root" value={root} pattern={CODE.source} maxLength={64} required onChange={e => setRoot(e.target.value)}/></> : null}
    {next === "fixture_written" ? <><label htmlFor="case-fixture">{st("studio.fixture")}</label><input id="case-fixture" value={fixture} required pattern={REF.source} onChange={e => setFixture(e.target.value)}/></> : null}
    {next === "proposed" ? <><label htmlFor="case-target">{st("studio.fixTarget")}</label><select id="case-target" value={fixTarget} onChange={e => setFixTarget(e.target.value)}>{["skill", "schema", "policy", "evaluator"].map(k => <option key={k} value={k}>{k}</option>)}</select><label htmlFor="case-fixref">{st("studio.fixRef")}</label><input id="case-fixref" value={fixRef} required pattern={REF.source} onChange={e => setFixRef(e.target.value)}/><label htmlFor="case-summary">{st("studio.summary")}</label><textarea id="case-summary" required value={summary} maxLength={200} onChange={e => setSummary(e.target.value)}/></> : null}
    {next === "rerun_passed" ? <><p className="mono">{item.fixture_ref}</p><label><input type="checkbox" checked={before} onChange={e => setBefore(e.target.checked)}/>{st("studio.before")}: fail</label><label><input type="checkbox" checked={after} onChange={e => setAfter(e.target.checked)}/>{st("studio.after")}: pass</label></> : null}
    {next === "enabled" ? <><label htmlFor="case-scope">{st("studio.scope")}</label><select id="case-scope" value={scope} onChange={e => setScope(e.target.value)}><option value="shadow">shadow</option><option value="workspace">workspace</option></select></> : null}
    {next === "rejected" || next === "rolled_back" ? <><label htmlFor="case-reason">{st("studio.code")}</label><input id="case-reason" value={reason} pattern={CODE.source} maxLength={64} required onChange={e => setReason(e.target.value)}/></> : null}
    <div className="studio-actions"><button type="submit" className="primary" disabled={busy || list.loading || !valid}>{st("studio.transition")}</button></div></form> : null}
  </section> : <Empty>{st("studio.caseDetails")}</Empty>}</div>
  {proposals ? <details open><summary>{st("studio.proposals")}</summary><pre className="json">{JSON.stringify(proposals, null, 2)}</pre></details> : null}</>;
}
