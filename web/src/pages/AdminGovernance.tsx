import { useState } from "react";
import { get, post, request } from "../api/client";
import { Confirm, Empty, ErrorBanner, Loading, Status, useAsync } from "../components/common";
import { useI18n } from "../i18n";
import { useStudio } from "../i18n/useStudio";
import { useSession } from "../session";
type Row = Record<string, unknown>;
const obj = (v: unknown): Row => v && typeof v === "object" && !Array.isArray(v) ? v as Row : {};
const text = (v: unknown) => v === null || v === undefined ? "—" : typeof v === "object" ? JSON.stringify(v) : String(v);
function useAction(reload: () => void) { const [busy, setBusy] = useState(false); const [error, setError] = useState<unknown>(null); return { busy, error, run: async (fn: () => Promise<void>) => { if (busy)
        return; setBusy(true); setError(null); try {
        await fn();
        reload();
    }
    catch (e) {
        setError(e);
    }
    finally {
        setBusy(false);
    } } }; }
export function SkillGovernance() {
    const { t } = useI18n();
    const st = useStudio();
    const { can, me } = useSession();
    const data = useAsync(s => get<{
        skills: Row[];
        rejected: Row[];
    }>("/api/v1/skills", s).then(r => r.data), []);
    const action = useAction(data.reload);
    const [reason, setReason] = useState("");
    const [revoke, setRevoke] = useState<string | null>(null);
    const [ack, setAck] = useState(false);
    return <>{data.error ? <ErrorBanner error={data.error} onRetry={data.reload}/> : null}{action.error ? <ErrorBanner error={action.error}/> : null}{data.loading && !data.data ? <Loading /> : null}
  <div className="toolbar"><button type="button" onClick={data.reload} disabled={data.loading}>{st("studio.refresh")}</button>{can("skills:approve") ? <label style={{ margin: 0 }}><input type="checkbox" checked={ack} onChange={e => setAck(e.target.checked)}/>{st("studio.approveExpansion")}</label> : null}</div>
  <div className="studio-card-list">{(data.data?.skills ?? []).map(skill => {
            const release = obj(skill.release);
            const status = text(skill.release_status);
            return <article key={text(skill.key)}><div className="studio-header"><h3 className="mono">{text(skill.key)}</h3><div className="toolbar"><Status value={status}/>{skill.active_in_workspace ? <span className="studio-badge">{st("studio.activate")}</span> : null}</div></div>
    <dl className="studio-metadata"><dt>{st("studio.scope")}</dt><dd>{text(skill.triggers)}</dd><dt>{st("studio.trace")}</dt><dd>{text(skill.in_flight_jobs)}</dd>{skill.allowed_tools ? <><dt>{st("studio.actions")}</dt><dd className="mono">{text(skill.allowed_tools)}</dd><dt>{st("studio.budget")}</dt><dd className="mono">{text(skill.budget)}</dd><dt>SHA-256</dt><dd className="mono">{text(skill.digest)}</dd></> : null}</dl>
    {release.validation ? <details><summary>{st("studio.evidence")}</summary><pre className="json">{JSON.stringify(release.validation, null, 2)}</pre><dl className="studio-metadata"><dt>{st("studio.principal")}</dt><dd>{text(release.author)} → {text(release.approver)}</dd></dl></details> : null}
    <div className="studio-actions">{can("skills:author") && status === "unregistered" ? <button type="button" disabled={action.busy} onClick={() => void action.run(async () => { await post("/api/v1/skills/releases", { skill_id: skill.skill_id, version: skill.version }); })}>{st("studio.register")}</button> : null}
    {can("skills:approve") && status === "validated" ? <button type="button" disabled={action.busy || release.author === me?.principal_id || !!release.capability_expansion && !ack} onClick={() => void action.run(async () => { await post(`/api/v1/skills/releases/${text(release.id)}/approve`, { acknowledge_expansion: ack }); })}>{st("studio.approve")}</button> : null}
    {can("skills:admin") && ["approved", "deprecated"].includes(status) ? <button type="button" disabled={action.busy} onClick={() => void action.run(async () => { await post(`/api/v1/skills/releases/${text(release.id)}/activate`); })}>{st("studio.activate")}</button> : null}
    {can("skills:admin") && skill.active_in_workspace ? <button type="button" disabled={action.busy} onClick={() => void action.run(async () => { await post(`/api/v1/skills/${text(skill.skill_id)}/rollback`); })}>{st("studio.rollback")}</button> : null}
    {can("skills:admin") && release.id && status !== "revoked" ? <button type="button" className="danger" disabled={action.busy} onClick={() => { setRevoke(text(release.id)); setReason(""); }}>{st("studio.revoke")}</button> : null}</div></article>;
        })}</div>
  {data.data?.skills.length === 0 ? <Empty /> : null}{data.data?.rejected.length ? <details><summary>{t("graph.reject")}</summary><pre className="json">{JSON.stringify(data.data.rejected, null, 2)}</pre></details> : null}
  {revoke ? <div className="studio-form" style={{ marginTop: 12 }}><label htmlFor="skill-reason">{st("studio.reason")}</label><input id="skill-reason" minLength={2} maxLength={200} value={reason} onChange={e => setReason(e.target.value)}/><div className="studio-actions"><button type="button" className="danger" disabled={action.busy || reason.trim().length < 3} onClick={() => void action.run(async () => { await post(`/api/v1/skills/releases/${revoke}/revoke`, { reason: reason.trim() }); setRevoke(null); })}>{st("studio.revoke")}</button><button type="button" onClick={() => setRevoke(null)}>{t("common.cancel")}</button></div></div> : null}</>;
}
export function MemoryGovernance() {
    const { t, dateTime } = useI18n();
    const st = useStudio();
    const { can, me } = useSession();
    const [status, setStatus] = useState("");
    const data = useAsync(s => get<{
        entries: Row[];
    }>(`/api/v1/memory${status ? `?status=${encodeURIComponent(status)}` : ""}`, s).then(r => r.data.entries), [status]);
    const action = useAction(data.reload);
    const [selected, setSelected] = useState<string | null>(null);
    const item = data.data?.find(r => r.id === selected);
    const [reason, setReason] = useState("");
    const [dependents, setDependents] = useState<Row | null>(null);
    const [propose, setPropose] = useState(false);
    const [kind, setKind] = useState("field_alias");
    const [value, setValue] = useState("{}");
    const [applicability, setApplicability] = useState("{}");
    const [refs, setRefs] = useState("[]");
    const [expires, setExpires] = useState(30);
    const [remove, setRemove] = useState(false);
    const [supersedes, setSupersedes] = useState("");
    return <>{data.error ? <ErrorBanner error={data.error} onRetry={data.reload}/> : null}{action.error ? <ErrorBanner error={action.error}/> : null}{data.loading && !data.data ? <Loading /> : null}<div className="toolbar"><select aria-label={st("studio.filter")} value={status} onChange={e => { setStatus(e.target.value); setSelected(null); }}><option value="">{st("studio.allStatuses")}</option>{["proposed", "approved", "published", "revoked", "deleted"].map(s => <option key={s} value={s}>{s}</option>)}</select><button type="button" onClick={data.reload}>{st("studio.refresh")}</button>{can("memory:propose") ? <button type="button" onClick={() => setPropose(v => !v)}>{st("studio.proposeMemory")}</button> : null}</div>
    {propose ? <form className="studio-form" onSubmit={e => { e.preventDefault(); void action.run(async () => { await post("/api/v1/memory", { kind, value: JSON.parse(value), applicability: JSON.parse(applicability), source_refs: JSON.parse(refs), expires_in_days: expires }); setPropose(false); }); }}><label htmlFor="memory-kind">{st("studio.type")}</label><select id="memory-kind" value={kind} onChange={e => setKind(e.target.value)}>{["field_alias", "classification_note", "workspace_preference"].map(k => <option key={k} value={k}>{k}</option>)}</select><div className="studio-detail-grid"><div><label htmlFor="memory-value">{st("studio.valueJson")}</label><textarea id="memory-value" className="mono" value={value} onChange={e => setValue(e.target.value)}/><label htmlFor="memory-domain">{st("studio.applicabilityJson")}</label><textarea id="memory-domain" className="mono" value={applicability} onChange={e => setApplicability(e.target.value)}/></div><div><label htmlFor="memory-refs">{st("studio.refsJson")}</label><textarea id="memory-refs" className="mono" value={refs} onChange={e => setRefs(e.target.value)}/><label htmlFor="memory-expiry">{st("studio.retentionDays")}</label><input id="memory-expiry" type="number" min={1} max={3650} value={expires} onChange={e => setExpires(Number(e.target.value))}/></div></div><div className="studio-actions"><button type="submit" className="primary" disabled={action.busy}>{st("studio.proposeMemory")}</button><button type="button" onClick={() => setPropose(false)}>{t("common.cancel")}</button></div></form> : null}
    <div className="studio-detail-grid"><section className="studio-table-wrap"><table className="data"><thead><tr><th>ID</th><th>{st("studio.type")}</th><th>{t("graph.status")}</th><th>{st("studio.retentionDays")}</th></tr></thead><tbody>{(data.data ?? []).map(r => <tr key={text(r.id)} aria-selected={r.id === selected}><td><button type="button" className="link mono" onClick={() => { setSelected(text(r.id)); setDependents(null); setReason(""); }}>{text(r.id)}</button></td><td>{text(r.kind)}</td><td><Status value={text(r.status)}/>{r.expired ? <span className="studio-warning"> · {st("studio.expired")}</span> : null}</td><td>{dateTime(r.expires_at as string | null)}</td></tr>)}</tbody></table>{data.data?.length === 0 ? <Empty /> : null}</section>
    {item ? <section className="studio-form"><h3 className="mono">{text(item.id)} · r{text(item.revision)}</h3><pre className="json">{JSON.stringify({ value: item.value, applicability: item.applicability, source_refs: item.source_refs, conflict_with: item.conflict_with }, null, 2)}</pre><dl className="studio-metadata"><dt>{st("studio.principal")}</dt><dd>{text(item.created_by)} → {text(item.reviewed_by)}</dd><dt>SHA-256</dt><dd className="mono">{text(item.content_digest)}</dd></dl>
    <div className="studio-actions">{can("memory:approve") && item.status === "proposed" ? <button type="button" disabled={action.busy || item.created_by === me?.principal_id} onClick={() => void action.run(async () => { await post(`/api/v1/memory/${selected}/approve`); })}>{st("studio.approve")}</button> : null}<button type="button" disabled={action.busy} onClick={() => void action.run(async () => setDependents((await get<Row>(`/api/v1/memory/${selected}/dependents`)).data))}>{st("studio.dependents")}</button></div>
    {can("memory:approve") && item.status === "approved" ? <><label htmlFor="memory-supersedes">{st("studio.supersedes")}</label><input id="memory-supersedes" value={supersedes} onChange={e => setSupersedes(e.target.value)}/><button type="button" disabled={action.busy} onClick={() => void action.run(async () => { await post(`/api/v1/memory/${selected}/publish`, { supersedes: supersedes || null }); })}>{st("studio.publish")}</button></> : null}
    {can("memory:approve") && !item.deleted && item.status !== "revoked" ? <><label htmlFor="memory-reason">{st("studio.reason")}</label><input id="memory-reason" value={reason} maxLength={200} onChange={e => setReason(e.target.value)}/><div className="studio-actions"><button type="button" className="danger" disabled={action.busy || reason.trim().length < 2} onClick={() => void action.run(async () => { await post(`/api/v1/memory/${selected}/revoke`, { reason: reason.trim() }); })}>{st("studio.revoke")}</button><button type="button" className="danger" disabled={action.busy} onClick={() => setRemove(true)}>{st("studio.deleteMemory")}</button></div></> : null}
    {dependents ? <><h3>{st("studio.dependents")}</h3>{Array.isArray(dependents.jobs) ? (dependents.jobs as string[]).map(id => <p key={id}><a className="mono" href={`#/jobs/${id}`}>{id}</a></p>) : null}{Array.isArray(dependents.jobs) && dependents.jobs.length === 0 ? <Empty /> : null}{dependents.truncated ? <p className="meta">{st("studio.truncated")}</p> : null}</> : null}</section> : <Empty />}</div>
    <Confirm open={remove} message={st("studio.deleteMemory")} onClose={() => setRemove(false)} onConfirm={() => void action.run(async () => { await request("DELETE", `/api/v1/memory/${selected}`); setSelected(null); })}/></>;
}
