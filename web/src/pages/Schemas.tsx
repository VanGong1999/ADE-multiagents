import { useEffect, useMemo, useState } from "react";
import { ApiError, get, post, request } from "../api/client";
import type { SchemaRow, SchemaValidation } from "../api/types";
import { Confirm, Empty, ErrorBanner, Loading, Status, useAsync } from "../components/common";
import { useI18n } from "../i18n";
import { useSession } from "../session";
import { useStudio } from "../i18n/useStudio";
import SchemaTree from "./SchemaTree";
import "../styles/studio.css";
const NAME = /^[a-z][a-z0-9_]{0,63}$/;
export default function Schemas() {
    const { t, dateTime } = useI18n();
    const st = useStudio();
    const [mode, setMode] = useState<"tree" | "json">("json");
    const [pending, setPending] = useState(false);
    const [loadVersion,setLoadVersion]=useState(0);
    const [fieldPending,setFieldPending]=useState(false);
    const [preview, setPreview] = useState<unknown>(null);
    const [against, setAgainst] = useState("");
    const [createKind, setCreateKind] = useState("template");
    const [payload, setPayload] = useState("");
    const [formFile, setFormFile] = useState<File | null>(null);
    const { can } = useSession();
    const editor = can("schemas:write");
    const publisher = can("schemas:publish");
    const list = useAsync((s) => get<{
        schemas: SchemaRow[];
    }>("/api/v1/schemas", s).then((r) => r.data.schemas), []);
    const templates = useAsync((s) => get<{
        templates: {
            name: string;
        }[];
    }>("/api/v1/schemas/templates", s).then((r) => r.data.templates), []);
    const [selected, setSelected] = useState<string | null>(null);
    const [row, setRow] = useState<SchemaRow | null>(null);
    const [etag, setEtag] = useState<string | null>(null);
    const [text, setText] = useState("");
    const [parseError, setParseError] = useState<string | null>(null);
    const [validation, setValidation] = useState<SchemaValidation | null>(null);
    const [diff, setDiff] = useState<unknown>(null);
    const [error, setError] = useState<unknown>(null);
    const [breaking, setBreaking] = useState(false);
    const [newName, setNewName] = useState("");
    const [newTemplate, setNewTemplate] = useState("");
    const [saved, setSaved] = useState(false);
    useEffect(() => {
        if (!selected)
            return;
        const ctl = new AbortController();
        setFieldPending(false);
        setValidation(null);
        setDiff(null);
        setError(null);
        setSaved(false);
        setRow(null);
        setText("");
        setPreview(null);
        setParseError(null);
        get<SchemaRow>(`/api/v1/schemas/${selected}`, ctl.signal).then((r) => {
            if(ctl.signal.aborted)return;
            setRow(r.data);
            setEtag(r.etag ?? r.data.digest);
            setText(JSON.stringify(r.data.document ?? {}, null, 2));
        }, (e: unknown) => {
            if (!(e instanceof DOMException && e.name === "AbortError"))
                setError(e);
        });
        return () => ctl.abort();
    }, [selected,loadVersion]);
    const parsed = (): Record<string, unknown> | null => {
        try {
            const v = JSON.parse(text) as unknown;
            if (!v || typeof v !== "object" || Array.isArray(v)) {
                setParseError(st("studio.invalid"));
                return null;
            }
            setParseError(null);
            return v as Record<string, unknown>;
        }
        catch (e) {
            setParseError(String(e));
            return null;
        }
    };
    const dirty = fieldPending || !!row && text !== JSON.stringify(row.document ?? {}, null, 2);
    const chooseMode=(next:"tree"|"json")=>{if(next===mode)return;if(fieldPending&&!window.confirm(st("studio.discard")))return;setFieldPending(false);setMode(next);};
    const treeDocument = useMemo(() => { try {
        const value = JSON.parse(text) as unknown;
        return value && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : null;
    }
    catch {
        return null;
    } }, [text]);
    const selectVersion = (id: string) => { if(pending)return; if (dirty && !window.confirm(st("studio.discard")))
        return; setSelected(id); };
    const changeText = (next: string) => { setText(next); setSaved(false); setValidation(null); setPreview(null); setParseError(null); };
    const run = async (fn: () => Promise<void>) => {
        if (pending)
            return;
        setPending(true);
        setError(null);
        try {
            await fn();
        }
        catch (e) {
            if (e instanceof ApiError && e.code === "BREAKING_CHANGE") {
                setDiff(e.details);
                setBreaking(true);
            }
            else
                setError(e);
        }
        finally {
            setPending(false);
        }
    };
    const validate = () => run(async () => {
        const doc = parsed();
        if (!doc)
            return;
        setValidation((await post<SchemaValidation>("/api/v1/schemas/validate", doc)).data);
    });
    const save = () => run(async () => {
        const doc = parsed();
        if (!doc || !row)
            return;
        const r = await request<SchemaRow>("PUT", `/api/v1/schemas/${row.id}`, { body: doc, ifMatch: etag });
        setRow(r.data);
        setEtag(r.etag ?? r.data.digest);
        setText(JSON.stringify(r.data.document ?? doc, null, 2));
        setSaved(true);
        list.reload();
    });
    const showDiff = () => run(async () => {
        if (!row)
            return;
        const prev = against ? (list.data ?? []).find(x => x.id === against) : (list.data ?? []).filter((x) => x.name === row.name && x.version < row.version).sort((a, b) => b.version - a.version)[0];
        if (!prev)
            return setDiff({ message: st("studio.noPrevious") });
        setDiff((await get(`/api/v1/schemas/${row.id}/diff?against=${encodeURIComponent(prev.id)}`)).data);
    });
    const publish = (allow: boolean) => run(async () => {
        if (!row || dirty)
            return;
        const r = await post<SchemaRow>(`/api/v1/schemas/${row.id}/publish`, { allow_breaking: allow });
        setRow({ ...row, ...r.data });
        setBreaking(false);
        list.reload();
    });
    const create = () => { if(dirty&&!window.confirm(st("studio.discard")))return; return run(async () => {
        let r;
        if (createKind === "form") {
            if (!formFile)
                return;
            const form = new FormData();
            form.set("name", newName);
            form.set("file", formFile);
            r = await request<SchemaRow>("POST", "/api/v1/schemas/drafts/acroform", { form });
        }
        else {
            let source: unknown = newTemplate;
            if (createKind === "names")
                source = payload.split(/[\n,]/).map(x => x.trim()).filter(Boolean);
            else if (createKind !== "template")
                source = JSON.parse(payload);
            r = await post<SchemaRow>("/api/v1/schemas", { name: newName, [createKind === "names" ? "field_names" : createKind]: source });
        }
        setNewName("");
        list.reload();
        setSelected(r.data.id);
    });
    };
    const draft = row?.status === "draft";
    return (<>
      <div className="studio-header"><h1>{t("schema.title")}</h1><span className="studio-badge">JSON Schema 2020-12</span></div><p className="studio-intro">{st("studio.inherited")}</p>
      <div className="studio-layout">
        <section className="panel">
          <h2>{t("schema.versions")}</h2>{!row && error ? <ErrorBanner error={error}/> : null}
          {list.error ? <ErrorBanner error={list.error} onRetry={list.reload}/> : null}
          {list.loading && !list.data ? <Loading /> : null}
          {list.data && list.data.length === 0 ? <Empty /> : null}
          <table className="data">
            <tbody>
              {(list.data ?? []).map((s) => (<tr key={s.id} className="clickable" aria-selected={s.id === selected} onClick={() => selectVersion(s.id)}>
                  <td>
                    <button type="button" className="link mono" onClick={(e) => { e.stopPropagation(); selectVersion(s.id); }}>
                      {s.name}
                    </button>
                  </td>
                  <td className="num">v{s.version}</td>
                  <td>
                    <Status value={s.status === "published" ? "succeeded" : s.status === "draft" ? "pending" : "skipped"}/>
                    <span className="meta"> {s.status}</span>
                  </td>
                </tr>))}
            </tbody>
          </table>
          {editor ? (<>
              <h3 style={{ marginTop: 12 }}>{t("schema.newDraft")}</h3>
              <label htmlFor="sc-name">{t("schema.name")}</label>
              <input id="sc-name" value={newName} onChange={(e) => setNewName(e.target.value)} pattern={NAME.source}/>
              <label htmlFor="sc-source">{st("studio.import")}</label><select id="sc-source" value={createKind} onChange={e => setCreateKind(e.target.value)}>{["template", "example", "names", "document", "form"].map(k => <option key={k} value={k}>{st(`studio.${k}` as Parameters<typeof st>[0])}</option>)}</select>
              {createKind === "template" ? <><label htmlFor="sc-tpl">{t("schema.templates")}</label>
              <select id="sc-tpl" value={newTemplate} onChange={(e) => setNewTemplate(e.target.value)}>
                <option value="">—</option>
                {(templates.data ?? []).map((x) => (<option key={x.name} value={x.name}>
                    {x.name}
                  </option>))}
              </select></> : createKind === "form" ? <><label htmlFor="sc-form">{st("studio.form")}</label><input type="file" id="sc-form" accept="application/pdf" onChange={e => setFormFile(e.target.files?.[0] ?? null)}/></> : <><label htmlFor="sc-payload">{st("studio.payload")}</label><textarea id="sc-payload" value={payload} onChange={e => setPayload(e.target.value)} className="mono"/></>}
              <button type="button" disabled={pending || !NAME.test(newName) || (createKind === "template" ? !newTemplate : createKind === "form" ? !formFile : !payload.trim())} onClick={() => void create()}>
                {createKind === "template" ? t("schema.newDraft") : st("studio.createDraft")}
              </button>
            </>) : null}
        </section>
        <section className="panel">
          {!row ? <Empty /> : null}
          {row ? (<>
              <h2>
                <span className="mono">{row.name}</span> v{row.version} <span className="meta">{row.status}</span>
              </h2>
              <p className="meta">
                {row.digest.slice(0, 16)} · {dateTime(row.created_at)}
              </p>
              {!draft ? <div className="banner info">{t("schema.readonly")}</div> : null}
              {error ? <><ErrorBanner error={error} onRetry={error instanceof ApiError&&error.status===412?()=>{if(!dirty||window.confirm(st("studio.discard")))setLoadVersion(n=>n+1);}:undefined}/>{error instanceof ApiError && error.details?.path ? <p className="mono studio-warning" role="alert">{String(error.details.path)}: {error.message}</p> : null}</> : null}
              {parseError ? (<div className="banner err" role="alert">
                  {parseError}
                </div>) : null}
              <div className="tabs" role="tablist"><button type="button" role="tab" aria-selected={mode === "tree"} onClick={() => chooseMode("tree")}>{st("studio.tree")}</button><button type="button" role="tab" aria-selected={mode === "json"} onClick={() => chooseMode("json")}>{st("studio.json")}</button>{dirty ? <span className="studio-badge studio-warning">{st("studio.dirty")}</span> : null}</div>
              {mode === "tree" && treeDocument ? <SchemaTree key={row.id} document={treeDocument} disabled={!draft || !editor || pending} onPendingChange={setFieldPending} onChange={doc => changeText(JSON.stringify(doc, null, 2))}/> : <><label htmlFor="sc-doc">{t("schema.fields")}</label>
              <textarea id="sc-doc" value={text} onChange={(e) => {
                    changeText(e.target.value);
                }} readOnly={!draft || !editor} spellCheck={false} className="mono" style={{ width: "100%", minHeight: 320 }}/></>}
              {fieldPending?<p className="meta" role="status">{st("studio.applyFirst")}</p>:null}
              <div className="toolbar" style={{ marginTop: 8 }}>
                <button type="button" disabled={pending || fieldPending} onClick={() => { const doc = parsed(); if (!doc)
            return; const blob = new Blob([JSON.stringify(doc, null, 2)], { type: "application/schema+json" }); const url = URL.createObjectURL(blob); const a = document.createElement("a"); a.href = url; a.download = `${row.name}-v${row.version}.json`; a.click(); URL.revokeObjectURL(url); }}>{st("studio.exportSchema")}</button>
                <button type="button" disabled={pending || fieldPending} onClick={() => void validate()}>
                  {t("schema.validate")}
                </button>
                {draft && editor ? (<>
                    <button type="button" disabled={pending || fieldPending} onClick={() => void save()}>
                      {t("schema.save")}
                    </button>
                    {publisher ? (<button type="button" className="primary" disabled={pending || dirty} onClick={() => void publish(false)}>
                        {t("schema.publish")}
                      </button>) : null}
                  </>) : null}
                <select aria-label={st("studio.chooseVersion")} value={against} onChange={e => setAgainst(e.target.value)}><option value="">{st("studio.chooseVersion")}</option>{(list.data ?? []).filter(x => x.name === row.name && x.id !== row.id).map(x => <option key={x.id} value={x.id}>v{x.version}</option>)}</select>
                <button type="button" disabled={pending} onClick={() => void showDiff()}>
                  {t("schema.diff")}
                </button>
                <button type="button" disabled={pending || dirty} onClick={() => void run(async () => setPreview((await get(`/api/v1/schemas/${row.id}/preview`)).data))}>{st("studio.preview")}</button>
                {editor && !draft ? <button type="button" disabled={pending} onClick={() => void run(async () => { const next = await post<SchemaRow>("/api/v1/schemas", { name: row.name, document: row.document }); list.reload(); setSelected(next.data.id); })}>{st("studio.newVersion")}</button> : null}
                {publisher && row.status !== "archived" ? <button type="button" disabled={pending || dirty} onClick={() => void run(async () => { const archived = await post<SchemaRow>(`/api/v1/schemas/${row.id}/archive`); setRow(archived.data); list.reload(); })}>{st("studio.archive")}</button> : null}
                {saved ? (<span role="status" className="meta">
                    {t("state.saved")}
                  </span>) : null}
              </div>
              {validation ? (<>
                  <p role="status">{t("schema.valid", { digest: validation.digest.slice(0, 16) })}</p>
                  <table className="data">
                    <tbody>
                      {validation.fields.map((f) => (<tr key={f.path}>
                          <td className="mono">{f.path}</td>
                          <td>{f.type}</td>
                          <td>{f.required ? st("studio.required") : ""}</td>
                          <td>{f.nullable ? st("studio.nullable") : ""}</td>
                        </tr>))}
                    </tbody>
                  </table>
                </>) : null}
              {preview ? <pre className="json">{JSON.stringify(preview, null, 2)}</pre> : null}
              {diff ? <pre className="json">{JSON.stringify(diff, null, 2)}</pre> : null}
            </>) : null}
        </section>
      </div>
      <Confirm open={breaking} message={t("schema.breaking")} onClose={() => setBreaking(false)} onConfirm={() => void publish(true)}/>
    </>);
}
