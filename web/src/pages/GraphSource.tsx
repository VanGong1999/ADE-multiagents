import { useEffect, useState } from "react";
import { artifactUrl, releaseBlob } from "../api/client";
import type { Atom, Page } from "../api/types";
import { Empty, ErrorBanner, Loading } from "../components/common";
import { useI18n } from "../i18n";
export function GraphSource({ page, zoom, selected, evidence, onPick }: {
    page: Page;
    zoom: number;
    selected: string | null;
    evidence: Set<string>;
    onPick: (atom: Atom) => void;
}) {
    const { t } = useI18n();
    const [image, setImage] = useState<string | null>(null);
    const [error, setError] = useState<unknown>(null);
    useEffect(() => { const controller = new AbortController(); let url: string | null = null; setImage(null); setError(null); if (page.render_artifact_id)
        void artifactUrl(page.render_artifact_id, controller.signal).then(result => { url = result; if (controller.signal.aborted)
            releaseBlob(result);
        else
            setImage(result); }, reason => { if (!controller.signal.aborted)
            setError(reason); }); return () => { controller.abort(); if (url)
        releaseBlob(url); }; }, [page.render_artifact_id]);
    const priority: Record<string, number> = { table: 0, block: 1, line: 2, cell: 3 };
    const regions = page.atoms.filter(a => a.polygon && a.kind in priority).sort((a, b) => (priority[a.kind] ?? 0) - (priority[b.kind] ?? 0));
    return <>{error ? <ErrorBanner error={error}/> : null}{!page.render_artifact_id ? <Empty>{t("workbench.failedPage")}</Empty> : !image ? <Loading /> : <div className="canvas-wrap"><div className="stage" style={{ position: "relative", width: page.width_px * zoom, height: page.height_px * zoom }}><img src={image} alt={t("workbench.page", { n: page.page_index + 1 })} width={page.width_px * zoom} height={page.height_px * zoom}/><svg width={page.width_px * zoom} height={page.height_px * zoom} viewBox={`0 0 ${page.width_px} ${page.height_px}`} aria-hidden="true">{regions.map(a => <polygon key={a.atom_id} className={`line${a.atom_id === selected ? " selected" : ""}`} data-source-atom={a.atom_id} points={a.polygon!.map(([x, y]) => `${x},${y}`).join(" ")} onClick={() => onPick(a)}/>)}{page.atoms.filter(a => a.polygon && (evidence.has(a.atom_id) || a.atom_id === selected)).map(a => <polygon key={`highlight-${a.atom_id}`} className={`evidence${a.atom_id === selected ? " selected" : ""}`} data-evidence={a.atom_id} points={a.polygon!.map(([x, y]) => `${x},${y}`).join(" ")}/>)}</svg></div></div>}</>;
}
export function GraphTables({ page, selected, onPick }: {
    page: Page;
    selected: string | null;
    onPick: (atom: Atom) => void;
}) {
    const { t } = useI18n();
    const tables = page.atoms.filter(a => a.kind === "table");
    const [rowPage, setRowPage] = useState(0);
    useEffect(() => {
        const cell=page.atoms.find(a=>a.atom_id===selected&&a.kind==="cell");
        if(!cell){setRowPage(0);return;}
        const rows=[...new Set(page.atoms.filter(a=>a.kind==="cell"&&a.parent_id===cell.parent_id).map(a=>a.attributes?.row).filter((value):value is number=>typeof value==="number"&&Number.isInteger(value)&&value>=0))].sort((a,b)=>a-b);
        const row=typeof cell.attributes?.row==="number"?cell.attributes.row:-1;
        setRowPage(Math.max(0,Math.floor(rows.indexOf(row)/50)));
    }, [page.page_index, selected]);
    if (tables.length === 0)
        return null;
    return <section className="panel" style={{ marginTop: 14 }}><h2>{t("workbench.tables")}</h2>{tables.map(table => {
            const cells = page.atoms.filter(a => a.kind === "cell" && a.parent_id === table.atom_id);
            const at = (a: Atom, key: string) => typeof a.attributes?.[key] === "number" && Number.isInteger(a.attributes[key]) && Number(a.attributes[key]) >= 0 ? Number(a.attributes[key]) : null;
            const rowIds = [...new Set(cells.map(c => at(c, "row")).filter((n): n is number => n !== null))].sort((a, b) => a - b);
            const currentPage = rowPage;
            const pages = Math.max(1, Math.ceil(rowIds.length / 50));
            const safe = Math.max(0, Math.min(currentPage, pages - 1));
            return <div key={table.atom_id} className="studio-table-wrap"><p className="meta mono">{table.atom_id}</p><table className="data grid" data-table={table.atom_id} aria-label={t("workbench.tables")}><tbody>{rowIds.slice(safe * 50, (safe + 1) * 50).map(row => <tr key={row}>{cells.filter(c => at(c, "row") === row).sort((a, b) => (at(a, "col") ?? 0) - (at(b, "col") ?? 0)).map(cell => { const content = String(cell.attributes?.content ?? (cell.text ? "text" : "unread")); return <td key={cell.atom_id} rowSpan={Math.max(1, at(cell, "row_span") ?? 1)} colSpan={Math.max(1, at(cell, "col_span") ?? 1)} data-content={content}><button type="button" className="link" aria-pressed={cell.atom_id === selected} onClick={() => onPick(cell)}>{content === "text" ? cell.text : content === "empty" ? t("workbench.cellEmpty") : content === "conflict" ? t("workbench.cellConflict") : t("workbench.cellUnread")}</button></td>; })}</tr>)}</tbody></table>{cells.some(c => at(c, "row") === null) ? <div className="studio-node-list">{cells.filter(c => at(c, "row") === null).map(c => <button type="button" key={c.atom_id} onClick={() => onPick(c)}>{c.text || t("workbench.cellUnread")}</button>)}</div> : null}{pages > 1 ? <div className="toolbar"><button type="button" disabled={safe === 0} onClick={() => setRowPage(safe - 1)}>{t("common.prev")}</button><span>{safe + 1}/{pages}</span><button type="button" disabled={safe + 1 >= pages} onClick={() => setRowPage(safe + 1)}>{t("common.next")}</button></div> : null}</div>;
        })}</section>;
}
