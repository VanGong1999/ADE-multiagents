import { useEffect, useState } from "react";
import { ApiError, get, post, qs, request } from "../api/client";
import { Confirm, Empty, ErrorBanner, Loading, useAsync } from "../components/common";
import { useI18n } from "../i18n";
import { useStudio } from "../i18n/useStudio";
import { useSession } from "../session";
type Member = {
    id: string;
    principal_id: string;
    roles: string[];
    granted_by: string;
    created_at: string;
    revoked_at: string | null;
    etag: string;
};
type Key = {
    id: string;
    principal_id: string;
    masked: string;
    created_at: string;
    expires_at: string | null;
    revoked_at: string | null;
    bound: boolean;
};
const ROLES = ["operator", "reviewer", "viewer"];
export function WorkspaceAccess({ kind }: {
    kind: "members" | "keys";
}) {
    const { t, dateTime } = useI18n();
    const st = useStudio();
    const { me, can } = useSession();
    const ws = me?.workspace_id ?? "";
    const data = useAsync(async (s) => kind === "members" ? (await get<{
        members: Member[];
        home_principals: {
            principal_id: string;
            roles: string[];
            disabled: boolean;
        }[];
    }>(`/api/v1/workspaces/${ws}/members`, s)).data : (await get<{
        keys: Key[];
    }>(`/api/v1/workspaces/${ws}/keys`, s)).data, [ws, kind]);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState<unknown>(null);
    const [principal, setPrincipal] = useState("");
    const [roles, setRoles] = useState(["viewer"]);
    const [expiry, setExpiry] = useState(86400);
    const [secret, setSecret] = useState<string | null>(null);
    const [edit, setEdit] = useState<Member | null>(null);
    const [revoke, setRevoke] = useState<string | null>(null);
    useEffect(() => { setSecret(null); setError(null); setEdit(null); setPrincipal(""); }, [kind, ws]);
    const run = async (fn: () => Promise<void>) => { if (busy)
        return; setBusy(true); setError(null); try {
        await fn();
        data.reload();
    }
    catch (e) {
        setError(e);
        if (e instanceof ApiError && e.status === 412)
            data.reload();
    }
    finally {
        setBusy(false);
    } };
    const permitted = can(kind === "keys" ? "keys:manage" : "workspaces:admin");
    const members = data.data && "members" in data.data ? data.data.members : [];
    const keys = data.data && "keys" in data.data ? data.data.keys : [];
    return <>{data.error ? <ErrorBanner error={data.error} onRetry={data.reload}/> : null}{error ? <ErrorBanner error={error}/> : null}{data.loading && !data.data ? <Loading /> : null}
    {kind === "keys" ? <p className="meta">{t("admin.keyStatus")}</p> : null}
    {secret ? <div className="banner info" role="status"><strong>{st("studio.keyOnce")}</strong><p className="studio-secret">{secret}</p><button type="button" onClick={() => void navigator.clipboard.writeText(secret)}>{t("state.copy")}</button><button type="button" onClick={() => setSecret(null)}>{t("common.close")}</button></div> : null}
    <div className="studio-table-wrap"><table className="data" aria-label={kind === "members" ? t("admin.members") : t("admin.keys")}><thead><tr><th>{st("studio.principal")}</th><th>{kind === "keys" ? t("admin.keys") : st("studio.roles")}</th><th>{t("jobs.created")}</th><th>{st("studio.reviewState")}</th><th>{st("studio.actions")}</th></tr></thead><tbody>
    {kind === "members" ? members.map(row => <tr key={row.id}><td className="mono">{row.principal_id}</td><td>{row.roles.join(", ")}</td><td>{dateTime(row.created_at)}</td><td>{row.revoked_at ? dateTime(row.revoked_at) : "—"}</td><td>{permitted && !row.revoked_at ? <div className="toolbar"><button type="button" disabled={busy} onClick={() => { setEdit(row); setPrincipal(row.principal_id); setRoles(row.roles); }}>{st("studio.edit")}</button><button type="button" className="danger" disabled={busy} onClick={() => setRevoke(row.id)}>{t("admin.revoke")}</button></div> : null}</td></tr>) : keys.map(row => <tr key={row.id}><td className="mono">{row.principal_id}</td><td className="mono">{row.masked}</td><td>{dateTime(row.created_at)}<p className="meta">{dateTime(row.expires_at)}</p></td><td>{row.revoked_at ? dateTime(row.revoked_at) : row.bound ? st("studio.boundKey") : st("studio.homeKey")}</td><td>{permitted && !row.revoked_at ? <button type="button" className="danger" disabled={busy} onClick={() => setRevoke(row.id)}>{t("admin.revoke")}</button> : null}</td></tr>)}
    </tbody></table></div>{!data.loading && (kind === "members" ? members : keys).length === 0 ? <Empty /> : null}
    {kind === "members" && data.data && "home_principals" in data.data && data.data.home_principals.length ? <details><summary>{st("studio.homePrincipals")}</summary><table className="data"><tbody>{data.data.home_principals.map(row => <tr key={row.principal_id}><td className="mono">{row.principal_id}</td><td>{row.roles.join(", ")}</td><td>{row.disabled ? st("studio.expired") : "—"}</td></tr>)}</tbody></table></details> : null}
    {permitted ? <form className="studio-form" style={{ marginTop: 14 }} onSubmit={e => { e.preventDefault(); void run(async () => { if (kind === "keys") {
            const minted = await post<{
                api_key: string;
            }>(`/api/v1/workspaces/${ws}/keys`, { principal_id: principal, ttl_s: expiry });
            setSecret(minted.data.api_key);
        }
        else if (edit) {
            await request("PATCH", `/api/v1/workspaces/${ws}/members/${edit.id}`, { body: { roles }, ifMatch: edit.etag });
            setEdit(null);
            setPrincipal("");
        }
        else {
            await post(`/api/v1/workspaces/${ws}/members`, { principal_id: principal, roles });
            setPrincipal("");
        } }); }}>
      <h3>{kind === "keys" ? st("studio.mint") : edit ? st("studio.edit") : st("studio.grant")}</h3><label htmlFor="access-principal">{st("studio.principal")}</label><input id="access-principal" required maxLength={40} value={principal} disabled={!!edit} onChange={e => setPrincipal(e.target.value)}/>
      {kind === "keys" ? <><label htmlFor="key-expiry">{st("studio.keyExpiry")}</label><input id="key-expiry" type="number" min={60} max={31622400} required value={expiry} onChange={e => setExpiry(Number(e.target.value))}/></> : <div className="studio-checks">{ROLES.map(role => <label key={role}><input type="checkbox" checked={roles.includes(role)} onChange={e => setRoles(prev => e.target.checked ? [...prev, role] : prev.filter(v => v !== role))}/>{role}</label>)}</div>}
      <div className="studio-actions"><button type="submit" className="primary" disabled={busy || !principal || kind === "members" && roles.length === 0}>{kind === "keys" ? st("studio.mint") : edit ? st("studio.apply") : st("studio.grant")}</button>{edit ? <button type="button" onClick={() => { setEdit(null); setPrincipal(""); }}>{t("common.cancel")}</button> : null}</div>
    </form> : null}
    <Confirm open={revoke !== null} message={`${t("admin.revoke")}: ${revoke ?? ""}`} onClose={() => setRevoke(null)} onConfirm={() => void run(async () => { await request("DELETE", `/api/v1/workspaces/${ws}/${kind}/${revoke}`); })}/></>;
}
interface Policy {
    version: number;
    etag: string;
    policy: Record<string, number | null>;
    ceilings: Record<string, number>;
}
export function WorkspacePolicy() {
    const st = useStudio();
    const { me, can } = useSession();
    const ws = me?.workspace_id ?? "";
    const data = useAsync(s => get<Policy>(`/api/v1/workspaces/${ws}/policy`, s).then(r => r.data), [ws]);
    const [values, setValues] = useState<Record<string, number | null>>({});
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState<unknown>(null);
    const [saved, setSaved] = useState(false);
    useEffect(() => { if (data.data)
        setValues(data.data.policy); }, [data.data]);
    const names = { max_active_jobs: st("studio.activeJobs"), max_pages_per_job: st("studio.pagesPerJob"), retention_days: st("studio.retentionDays") };
    return <>{data.error ? <ErrorBanner error={data.error} onRetry={data.reload}/> : null}{error ? <ErrorBanner error={error}/> : null}{data.loading && !data.data ? <Loading /> : null}{data.data ? <form className="studio-form" onSubmit={e => { e.preventDefault(); if (busy || !data.data)
        return; setBusy(true); setSaved(false); setError(null); void request<Policy>("PATCH", `/api/v1/workspaces/${ws}/policy`, { body: values, ifMatch: data.data.etag }).then(r => { data.set(r.data); setSaved(true); }, e => { setError(e); if (e instanceof ApiError && e.status === 412)
        data.reload(); }).finally(() => setBusy(false)); }}><h2>{st("studio.policy")} · v{data.data.version}</h2>{Object.entries(names).map(([key, label]) => <div key={key}><label htmlFor={`policy-${key}`}>{label} <span className="meta">≤ {data.data!.ceilings[key]}</span></label><input id={`policy-${key}`} type="number" required={key !== "retention_days"} disabled={!can("workspaces:admin")} min={1} max={data.data!.ceilings[key]} value={values[key] ?? ""} onChange={e => { setSaved(false); setValues(prev => ({ ...prev, [key]: e.target.value === "" ? null : Number(e.target.value) })); }}/></div>)}{can("workspaces:admin") ? <div className="studio-actions"><button type="submit" className="primary" disabled={busy}>{st("studio.savePolicy")}</button><button type="button" disabled={busy} onClick={data.reload}>{st("studio.refresh")}</button></div> : null}{saved ? <p role="status">{st("studio.policySaved")}</p> : null}</form> : null}</>;
}
export function WorkspaceAudit() {
    const { t, dateTime } = useI18n();
    const st = useStudio();
    const { me } = useSession();
    const [filter, setFilter] = useState("");
    const [applied, setApplied] = useState("");
    const [cursors, setCursors] = useState<(string | null)[]>([null]);
    const cursor = cursors[cursors.length - 1];
    const data = useAsync(s => get<{
        events: {
            id: string;
            at: string;
            actor: string;
            action: string;
            target: string;
        }[];
        next_cursor: string | null;
    }>(`/api/v1/workspaces/${me?.workspace_id}/audit-events${qs({ limit: 50, action: applied, cursor })}`, s).then(r => r.data), [me?.workspace_id, applied, cursor]);
    return <><form className="toolbar" onSubmit={e => { e.preventDefault(); setApplied(filter); setCursors([null]); }}><input className="studio-filter" aria-label={st("studio.auditAction")} placeholder={st("studio.auditAction")} value={filter} onChange={e => setFilter(e.target.value)}/><button type="submit">{st("studio.filter")}</button><button type="button" onClick={data.reload}>{st("studio.refresh")}</button></form>{data.error ? <ErrorBanner error={data.error} onRetry={data.reload}/> : null}{data.loading && !data.data ? <Loading /> : null}<div className="studio-table-wrap"><table className="data" aria-label={t("admin.audit")}><thead><tr><th>{t("jobs.created")}</th><th>{st("studio.principal")}</th><th>{st("studio.auditAction")}</th><th>{st("studio.fixTarget")}</th></tr></thead><tbody>{(data.data?.events ?? []).map(e => <tr key={e.id}><td>{dateTime(e.at)}</td><td className="mono">{e.actor}</td><td className="mono">{e.action}</td><td className="mono">{e.target}</td></tr>)}</tbody></table></div>{data.data?.events.length === 0 ? <Empty /> : null}<div className="toolbar"><button type="button" disabled={cursors.length < 2 || data.loading} onClick={() => setCursors(prev => prev.slice(0, -1))}>{t("common.prev")}</button><span className="num">{cursors.length}</span><button type="button" disabled={!data.data?.next_cursor || data.loading} onClick={() => setCursors(prev => [...prev, data.data!.next_cursor])}>{t("common.next")}</button></div></>;
}
