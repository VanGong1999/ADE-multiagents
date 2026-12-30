import { useState } from "react";

import type { Locate } from "./ReviewPanel";
import type { Point } from "../api/types";
import { post } from "../api/client";
import { hasKey, useI18n } from "../i18n";
import { Empty, ErrorBanner, Loading, useAsync } from "./common";

interface Projection {
  manifest: {
    warnings: string[];
    failed_pages: { index: number; reason: string | null }[];
    skipped_pages: { index: number; reason: string }[];
    blank_pages: number[];
    localization_coverage: {
      by_page: Record<string, { granularity: string | null; localized_fraction: number | null }>;
    };
  };
  pages: {
    grounding: { atom_id: string; kind: string; text: string | null; polygon: Point[] | null }[];
    tables: Record<string, string | Record<string, unknown>[] | null>;
  }[];
}

export default function ParsedPage({ documentId, revision, pageIndex, onLocate }: {
  documentId: string;
  revision: number;
  pageIndex: number;
  onLocate: (hit: Locate) => void;
}) {
  const { t } = useI18n();
  const [grain, setGrain] = useState("line");
  const [tableFormat, setTableFormat] = useState("markdown");
  const [offset, setOffset] = useState(0);
  const query = useAsync((signal) => post<Projection>(
    `/api/v1/documents/${documentId}/projections?revision=${revision}`,
    { page_indices: [pageIndex], grounding_granularity: grain, table_format: tableFormat },
    { signal },
  ).then(r => r.data), [documentId, revision, pageIndex, grain, tableFormat]);
  const page = query.data?.pages[0];
  const coverage = query.data?.manifest.localization_coverage.by_page[String(pageIndex)];
  const actual = coverage?.granularity;
  const manifest = query.data?.manifest;
  const failed = manifest?.failed_pages?.find(p => p.index === pageIndex);
  const skipped = manifest?.skipped_pages?.find(p => p.index === pageIndex);
  const n = pageIndex + 1;
  const issueKey = `inputError.${failed?.reason}`;
  const message = failed
    ? hasKey(issueKey) ? t("flow.pageIssue", { n, reason: t(issueKey) })
      : t("flow.failedPage", { n, reason: failed.reason || t("flow.unknownReason") })
    : skipped ? t(skipped.reason === "out_of_range" ? "flow.outOfRange" : "flow.unprocessed", { n })
    : manifest?.blank_pages?.includes(pageIndex) ? t("flow.blankPage", { n })
    : !page || (!page.grounding.length && !Object.keys(page.tables).length) ? t("flow.noRegions", { n })
    : null;
  const actualLabel = actual === "block" || actual === "line" || actual === "word" || actual === "character"
    ? t(`flow.${actual}`) : actual ?? "—";
  const size = 40;
  return <section className="parsed-page">
    <label>{t("flow.grain")} <select value={grain} onChange={e => { setGrain(e.target.value); setOffset(0); }}>
      {(["line", "word", "character"] as const).map(g => <option key={g} value={g}>{t(`flow.${g}`)}</option>)}
    </select></label>
    {query.loading ? <Loading/> : query.error ? <ErrorBanner error={query.error} onRetry={query.reload}/> : !page ? <Empty>{message}</Empty> : <>
      {message && <p role="status">{message}</p>}
      <p className="meta">{t("flow.coverage", {
        grain: actualLabel,
        percent: coverage?.localized_fraction == null ? "—" : `${Math.round(100 * coverage.localized_fraction)}%`,
      })}</p>
      {Object.keys(page.tables).length > 0 && <label>{t("flow.tableFormat")} <select
        value={tableFormat} onChange={e => setTableFormat(e.target.value)}>
        <option value="markdown">Markdown</option><option value="html">HTML</option><option value="json">JSON</option>
      </select></label>}
      {Object.entries(page.tables).map(([id, value]) => <details key={id}>
        <summary>{tableFormat === "markdown" ? "Markdown" : tableFormat.toUpperCase()} · {id}</summary>
        {query.data?.manifest.warnings?.includes(`markdown_flattened_spans:${id}`) && <p className="meta">{t("flow.flatTable")}</p>}
        {value === null ? <p>{t("flow.invalidTable")}</p> : <pre className="json">{typeof value === "string" ? value : JSON.stringify(value, null, 2)}</pre>}
      </details>)}
      <ol className="lines" start={offset + 1}>
        {page.grounding.slice(offset, offset + size).map(atom => <li key={atom.atom_id}>
          <button type="button" className="link" disabled={!atom.polygon?.length} onClick={() => onLocate({ pageIndex, atomId: atom.atom_id, polygon: atom.polygon })}>
            {atom.text || atom.kind}
          </button> <small className="meta">{atom.kind === "block" && atom.text ? t("flow.block") + " · " : ""}{atom.atom_id}</small>
        </li>)}
      </ol>
      {page.grounding.length > size && <div className="toolbar">
        <button type="button" disabled={offset === 0} onClick={() => setOffset(offset - size)}>{t("flow.previous")}</button>
        <span>{offset + 1}–{Math.min(offset + size, page.grounding.length)} / {page.grounding.length}</span>
        <button type="button" disabled={offset + size >= page.grounding.length} onClick={() => setOffset(offset + size)}>{t("flow.next")}</button>
      </div>}
    </>}
  </section>;
}
