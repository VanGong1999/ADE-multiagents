import { useEffect, useMemo, useRef, useState } from "react";
import { ApiError, get, post, qs, downloadUrl, releaseBlob } from "../api/client";
import type { Atom, GraphEdge, GraphNode, GraphView, Page } from "../api/types";
import { Empty, ErrorBanner, Loading, Status, useAsync } from "../components/common";
import { GraphSource, GraphTables } from "./GraphSource";
import { useI18n } from "../i18n";
import { useStudio } from "../i18n/useStudio";
import { useSession } from "../session";
import "../styles/studio.css";
const PAGE_SIZE = 50;
const PHYSICAL = new Set(["contains", "header_of", "key_value"]);
const LOGICAL = new Set(["continues", "refers_to", "footnote_of", "mention_of", "same_as", "evidence_of"]);
export default function GraphInspector({ documentId }: {
    documentId: string;
}) {
    const { t } = useI18n();
    const st = useStudio();
    const { can } = useSession();
    const view = useAsync((s) => get<GraphView>(`/api/v1/documents/${documentId}/graph`, s), [documentId]);
    const g = view.data?.data.document_id === documentId ? view.data.data : null;
    const [kind, setKind] = useState("");
    const [scope, setScope] = useState("");
    const [focus, setFocus] = useState("");
    const [neighborPage, setNeighborPage] = useState(0);
    const [status, setStatus] = useState("");
    const [query, setQuery] = useState("");
    const [page, setPage] = useState(0);
    const [selectedEdge, setSelectedEdge] = useState<string | null>(null);
    const [selectedNode, setSelectedNode] = useState<string | null>(null);
    const [edited, setEdited] = useState<number | null>(null);
    const [error, setError] = useState<unknown>(null);
    const [busy, setBusy] = useState(false);
    const [reason, setReason] = useState("");
    const [zoom, setZoom] = useState(.5);
    const selectedRow = useRef<HTMLTableRowElement>(null);
    useEffect(() => { setSelectedEdge(null); setSelectedNode(null); setEdited(null); setError(null); setPage(0); setReason(""); }, [documentId]);
    const nodes = useMemo(() => new Map((g?.graph.nodes ?? []).map((n) => [n.node_id, n])), [g]);
    const kinds = useMemo(() => [...new Set((g?.graph.edges ?? []).map((e) => e.kind))].sort(), [g]);
    const edge = g?.graph.edges.find(e => e.edge_id === selectedEdge);
    const node = nodes.get(selectedNode ?? edge?.src ?? "");
    const label = (id: string) => { const n = nodes.get(id); return n ? `${n.label || n.ref} · ${n.kind}${n.page_index !== null ? ` · p${n.page_index + 1}` : ""}` : id; };
    const focusedIds = useMemo(() => {
        if (!focus || !g)
            return null;
        const selected = nodes.get(focus);
        const ids = new Set([focus]);
        if (selected?.attrs.atom_kind === "table")
            g.graph.nodes.filter(n => n.attrs.table === selected.ref).forEach(n => ids.add(n.node_id));
        for (let depth = 0; depth < 4; depth++) {
            let changed = false;
            for (const e of g.graph.edges) {
                if (ids.size >= 2000)
                    break;
                if (e.kind === "contains" && ids.has(e.src) && !ids.has(e.dst)) {
                    ids.add(e.dst);
                    changed = true;
                }
            }
            if (!changed)
                break;
        }
        return ids;
    }, [focus, g, nodes]);
    const edges = useMemo(() => (g?.graph.edges ?? []).filter(e => (!focusedIds || focusedIds.has(e.src) || focusedIds.has(e.dst)) && (!kind || e.kind === kind) && (!scope || (scope === "physical" ? PHYSICAL : LOGICAL).has(e.kind)) && (!status || e.status === status) &&
        (!query || [e.kind, e.rule, e.src, e.dst, nodes.get(e.src)?.label, nodes.get(e.dst)?.label, ...e.reasons].join(" ").toLowerCase().includes(query.toLowerCase()))), [g, kind, scope, status, query, nodes, focusedIds]);
    const pages = Math.max(1, Math.ceil(edges.length / PAGE_SIZE));
    const safePage = Math.min(page, pages - 1);
    const shown = edges.slice(safePage * PAGE_SIZE, (safePage + 1) * PAGE_SIZE);
    const evidenceNodes = useMemo(() => {
        const refs = new Set(edge?.evidence ?? []);
        if (node?.ref)
            refs.add(node.ref);
        if (typeof node?.attrs.atom_id === "string")
            refs.add(node.attrs.atom_id);
        return (g?.graph.nodes ?? []).filter(n => refs.has(n.ref) || refs.has(n.node_id) || n.node_id === edge?.src || n.node_id === edge?.dst);
    }, [g, edge, node]);
    const sourcePage = node?.page_index ?? evidenceNodes.find(n => n.page_index !== null)?.page_index ?? null;
    const source = useAsync(async (s) => {
        if (sourcePage === null || !g || !can("jobs:read"))
            return null;
        return (await get<{
            revision: number;
            page: Page;
        }>(`/api/v1/documents/${documentId}/pages/${sourcePage}${qs({ revision: g.revision })}`, s)).data;
    }, [documentId, sourcePage, g?.revision, can("jobs:read")]);
    const sourceData = source.data?.revision === g?.revision && source.data?.page.page_index === sourcePage ? source.data.page : null;
    const evidenceIds = new Set([...(edge?.evidence ?? []), ...evidenceNodes.map(n => typeof n.attrs.atom_id === "string" ? n.attrs.atom_id : n.ref)]);
    const highlights = (sourceData?.atoms ?? []).filter(a => evidenceIds.has(a.atom_id) && a.polygon).map(a => ({ atomId: a.atom_id, polygon: a.polygon! }));
    const centerId = node?.node_id ?? shown[0]?.src;
    const neighborEdges = (g?.graph.edges ?? []).filter(e => e.src === centerId || e.dst === centerId);
    const neighborPages = Math.max(1, Math.ceil(neighborEdges.length / 24));
    const localPage = Math.min(neighborPage, neighborPages - 1);
    useEffect(() => setNeighborPage(0), [centerId]);
    const connected = useMemo(() => {
        const center = node?.node_id ?? shown[0]?.src;
        const ids = new Set<string>(center ? [center] : []);
        const local = (g?.graph.edges ?? []).filter(e => e.src === center || e.dst === center).slice(localPage * 24, (localPage + 1) * 24);
        local.forEach(e => { ids.add(e.src); ids.add(e.dst); });
        return [...ids].flatMap(id => nodes.get(id) ? [nodes.get(id)!] : []);
    }, [g, node, nodes, shown[0]?.src, localPage]);
    const positions = new Map(connected.map((n, index) => [n.node_id, { x: index === 0 ? 220 : (index % 2 ? 15 : 425), y: index === 0 ? 16 : 85 + Math.floor((index - 1) / 2) * 66 }]));
    const pickEdge = (e: GraphEdge) => { setSelectedEdge(e.edge_id); setSelectedNode(e.src); setReason(""); const index = edges.findIndex(x => x.edge_id === e.edge_id); if (index >= 0)
        setPage(Math.floor(index / PAGE_SIZE)); };
    const pickNode = (n: GraphNode) => { setReason(""); setSelectedNode(n.node_id); const relation = edges.find(e => e.src === n.node_id || e.dst === n.node_id); setSelectedEdge(relation?.edge_id ?? null); if (relation)
        setPage(Math.floor(edges.indexOf(relation) / PAGE_SIZE)); };
    const pickAtom = (atom: Atom) => { const n = g?.graph.nodes.find(n => n.ref === atom.atom_id); if (n)
        pickNode(n);
    else {
        const e = edges.find(e => e.evidence.includes(atom.atom_id));
        if (e)
            pickEdge(e);
    } };
    useEffect(() => { selectedRow.current?.scrollIntoView({ block: "nearest" }); }, [selectedEdge]);
    const edit = async (op: "confirm" | "reject") => {
        if (!edge || !g || busy || !reason.trim())
            return;
        setBusy(true);
        setError(null);
        try {
            const r = await post<GraphView>(`/api/v1/documents/${documentId}/graph/edits${qs({ revision: g.revision })}`, { ops: [{ op, edge_id: edge.edge_id, reason: reason.trim() }] }, { ifMatch: view.data?.etag ?? g.digest });
            setEdited(r.data.graph_revision);
            view.set(r);
            setReason("");
        }
        catch (e) {
            setError(e);
            if (e instanceof ApiError && e.status === 412) {
                setSelectedEdge(null);
                setSelectedNode(null);
                view.reload();
            }
        }
        finally {
            setBusy(false);
        }
    };
    const downloadGraph=async (format:"json"|"graphml")=>{
      if (!g || busy) return;
      setBusy(true);
      setError(null);
      try {
        const {url,sha256}=await downloadUrl(`/api/v1/documents/${documentId}/graph/export${qs({format,revision:g.revision})}`,"GET",{});
        try {
          if(sha256!==g.digest) throw new ApiError(412,"PRECONDITION_FAILED",t("ocr.graphChanged"));
          const a=document.createElement("a");
          a.href=url;
          a.download=`${documentId}-r${g.revision}-g${g.graph_revision}.graph.${format}`;
          a.click();
        } finally {
          setTimeout(()=>releaseBlob(url),1000);
        }
      } catch(err) {setError(err);} finally {setBusy(false);}
    };
    return <><div className="studio-header"><h1>{t("graph.title")} <span className="mono meta">{documentId}</span></h1><div className="toolbar">
      <button type="button" disabled={!g || busy} onClick={()=>void downloadGraph("json")}>{st("studio.exportGraph")}</button>
      <button type="button" disabled={!g || busy} onClick={()=>void downloadGraph("graphml")}>{t("ocr.graphml")}</button>
      <button type="button" onClick={view.reload} disabled={view.loading}>{st("studio.refresh")}</button></div></div><p className="studio-intro">{st("studio.fullscreenHint")}</p>
    {view.error ? <ErrorBanner error={view.error} onRetry={view.reload}/> : null}{view.loading && !g ? <Loading /> : null}
    {g ? <><p className="meta mono">{documentId} · {t("workbench.revision", { n: g.revision })} · graph r{g.graph_revision} · {g.digest.slice(0, 16)} · {t("graph.nodes")} {g.graph.nodes.length} · {t("graph.edges")} {g.graph.edges.length}</p>
    {g.redacted_nodes > 0 ? <div className="banner info">{t("graph.redacted", { n: g.redacted_nodes })}</div> : null}
    {edited !== null ? <div className="banner info" role="status">{t("graph.edited", { n: edited })}</div> : null}{error ? <ErrorBanner error={error}/> : null}
    <div className="toolbar"><input className="studio-filter" aria-label={st("studio.search")} placeholder={st("studio.search")} value={query} onChange={e => { setQuery(e.target.value); setPage(0); }}/>
      <select aria-label={st("studio.relations")} value={scope} onChange={e => { setScope(e.target.value); setPage(0); }}><option value="">{st("studio.allViews")}</option><option value="physical">{st("studio.physical")}</option><option value="logical">{st("studio.logical")}</option></select>
      <select aria-label={st("studio.focus")} value={focus} onChange={e => { setFocus(e.target.value); setPage(0); const n = nodes.get(e.target.value); if (n)
            pickNode(n); }}><option value="">{st("studio.focus")}</option>{g.graph.nodes.filter(n => n.kind === "section" || n.kind === "entity" || n.attrs.atom_kind === "table").slice(0, 1000).map(n => <option key={n.node_id} value={n.node_id}>{label(n.node_id)}</option>)}</select>
      <select id="g-kind" aria-label={t("graph.kind")} value={kind} onChange={e => { setKind(e.target.value); setPage(0); }}><option value="">{t("graph.allKinds")}</option>{kinds.map(k => <option key={k} value={k}>{k}</option>)}</select>
      <select aria-label={st("studio.reviewState")} value={status} onChange={e => { setStatus(e.target.value); setPage(0); }}><option value="">{st("studio.allStatuses")}</option>{["proposed", "confirmed", "rejected", "stale"].map(s => <option key={s} value={s}>{s}</option>)}</select></div>
    <div className="studio-graph-layout"><section className="panel"><div className="studio-panel-title"><h2>{st("studio.source")}</h2><div className="toolbar"><button type="button" aria-label={t("workbench.zoomOut")} disabled={zoom <= .2} onClick={() => setZoom(z => Math.max(.2, z - .1))}>−</button><span className="num">{Math.round(zoom * 100)}%</span><button type="button" aria-label={t("workbench.zoomIn")} disabled={zoom >= 2} onClick={() => setZoom(z => Math.min(2, z + .1))}>+</button></div></div>
      {source.error ? <ErrorBanner error={source.error} onRetry={source.reload}/> : null}
      <div className="studio-source wb-canvas">{source.loading && sourcePage !== null ? <Loading /> : sourceData ? <GraphSource page={sourceData} zoom={zoom} selected={typeof node?.attrs.atom_id === "string" ? node.attrs.atom_id : node?.ref ?? null} evidence={evidenceIds} onPick={pickAtom}/> : <Empty>{st("studio.noSource")}</Empty>}</div>
      <div className="studio-node-list">{evidenceNodes.map(n => <button type="button" key={n.node_id} aria-pressed={selectedNode === n.node_id} onClick={() => pickNode(n)}>{label(n.node_id)}</button>)}</div>
      {sourceData && highlights.length === 0 ? <p className="meta">{st("studio.noGeometry")}</p> : null}
    </section><section className="panel"><div className="studio-panel-title"><h2>{st("studio.relations")}</h2><div className="toolbar" aria-label={st("studio.localPage")}><button type="button" disabled={localPage === 0} onClick={() => setNeighborPage(localPage - 1)}>{t("common.prev")}</button><span className="num">{localPage + 1}/{neighborPages}</span><button type="button" disabled={localPage + 1 >= neighborPages} onClick={() => setNeighborPage(localPage + 1)}>{t("common.next")}</button></div></div><div className="studio-graph"><svg role="group" aria-label={st("studio.relations")} viewBox={`0 0 635 ${Math.max(300, 90 + Math.ceil((connected.length - 1) / 2) * 66)}`}>
      <defs><marker id="studio-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M 0 0 L 10 5 L 0 10 z" style={{ fill: "#7b9f8c", stroke: "none" }}/></marker></defs>
      {(g.graph.edges).filter(e => positions.has(e.src) && positions.has(e.dst)).slice(0, 100).map(e => { const a = positions.get(e.src)!, b = positions.get(e.dst)!; return <path key={e.edge_id} className={e.edge_id === selectedEdge ? "selected" : ""} markerEnd="url(#studio-arrow)" d={`M${a.x + 95},${a.y + 30} L${b.x + 95},${b.y + 20}`}/>; })}
      {connected.map(n => { const p = positions.get(n.node_id)!; return <g key={n.node_id} data-node={n.node_id} role="button" tabIndex={0} aria-label={label(n.node_id)} aria-pressed={node?.node_id === n.node_id} transform={`translate(${p.x},${p.y})`} onClick={() => pickNode(n)} onKeyDown={e => { if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            pickNode(n);
        } }}><rect width="190" height="44" rx="6"/><text x="10" y="18">{(n.label || n.ref).slice(0, 24)}</text><text x="10" y="34" style={{ fontSize: 10, fill: "#4f615a" }}>{n.kind}{n.page_index === null ? "" : ` · p${n.page_index + 1}`}</text></g>; })}
    </svg></div>
    {edge ? <section role="region" aria-label={st("studio.evidence")}><h3>{st("studio.evidence")}</h3><dl className="studio-metadata"><dt>{t("graph.kind")}</dt><dd className="mono">{edge.kind}</dd><dt>{t("graph.rule")}</dt><dd className="mono">{edge.rule}</dd><dt>{t("graph.status")}</dt><dd><Status value={edge.status}/></dd><dt>{st("studio.reason")}</dt><dd>{edge.reasons.join(" · ") || "—"}</dd><dt>{st("studio.columns")}</dt><dd className="mono">{edge.evidence.join(", ") || "—"}</dd></dl><details><summary>{st("studio.details")}</summary><pre className="json">{JSON.stringify({ features: edge.features, node }, null, 2)}</pre></details>
      {can("graph:write") && edge.status !== "stale" ? <><label htmlFor="graph-reason">{st("studio.reason")}</label><input id="graph-reason" value={reason} maxLength={200} onChange={e => setReason(e.target.value)}/><div className="studio-actions"><button type="button" disabled={busy || !reason.trim() || edge.status === "confirmed"} onClick={() => void edit("confirm")}>{t("graph.confirm")}</button><button type="button" className="danger" disabled={busy || !reason.trim() || edge.status === "rejected"} onClick={() => void edit("reject")}>{edge.status === "confirmed" ? st("studio.unbind") : t("graph.reject")}</button></div></> : null}</section> : <Empty>{st("studio.noSource")}</Empty>}
    </section></div>
    {sourceData ? <GraphTables page={sourceData} selected={node?.ref ?? null} onPick={pickAtom}/> : null}
    <section className="panel" style={{ marginTop: 14 }}><div className="studio-panel-title"><h2>{t("graph.edges")} <span className="meta num">{edges.length}</span></h2><div className="toolbar"><button type="button" disabled={safePage === 0} onClick={() => setPage(safePage - 1)}>{t("common.prev")}</button><span className="num">{t("graph.page", { n: safePage + 1, total: pages })}</span><button type="button" disabled={safePage + 1 >= pages} onClick={() => setPage(safePage + 1)}>{t("common.next")}</button></div></div>
      {shown.length === 0 ? <Empty /> : <div className="studio-table-wrap"><table className="data" aria-label={t("graph.edges")}><thead><tr><th>{t("graph.kind")}</th><th>src</th><th>dst</th><th>{t("graph.rule")}</th><th>{t("graph.status")}</th><th>{t("graph.evidence")}</th><th>{st("studio.actions")}</th></tr></thead><tbody>{shown.map(e => <tr key={e.edge_id} ref={e.edge_id === selectedEdge ? selectedRow : undefined} aria-selected={e.edge_id === selectedEdge}><td className="mono">{e.kind}</td><td><button type="button" className="link" onClick={() => pickNode(nodes.get(e.src)!)}>{label(e.src)}</button></td><td><button type="button" className="link" onClick={() => pickNode(nodes.get(e.dst)!)}>{label(e.dst)}</button></td><td className="mono meta">{e.rule}</td><td><Status value={e.status}/></td><td className="num">{e.evidence.length}</td><td><button type="button" onClick={() => pickEdge(e)} aria-label={st("studio.inspect")}>{st("studio.inspect")}</button></td></tr>)}</tbody></table></div>}
    </section></> : null}</>;
}
