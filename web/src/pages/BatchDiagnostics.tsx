import { useState } from "react";

import { BatchComparison } from "./BatchComparison";
import type { BatchArenaView, BenchmarkMeta } from "../api/types";
import { useI18n } from "../i18n";
import { reviewReason } from "../i18n/reviewReason";

export function BatchDiagnostics({ report, reports, baseline }: { report: BatchArenaView; reports: BenchmarkMeta[]; baseline: string }) {
  const { t, number } = useI18n();
  const [selected, setSelected] = useState("");
  const [issuesOnly, setIssuesOnly] = useState(true);
  const { files } = report.batch;
  const visible = files.filter(doc => !selected || doc.sample === selected);
  const fields = visible.flatMap(doc=>doc.critical_fields);
  const truth = fields.filter(f=>!["absent","inserted"].includes(f.status)).length;
  const pages = visible.flatMap(doc => (doc.ocr_pages ?? []).map(p => ({
    ...p, sample: doc.sample, errors: p.substitutions + p.deletions + p.insertions,
  })));
  const hasLocations = visible.some(doc => doc.critical_fields.some(f => f.location));
  const locations = visible.flatMap(doc => doc.critical_fields.flatMap(field => field.location ? [field.location] : []));
  const eligible = locations.filter(loc => ["matched", "low_overlap", "no_box"].includes(loc.status));
  const scored = pages.filter(p => p.reference_chars > 0);
  const chars = scored.reduce((sum, p) => sum + p.reference_chars, 0);
  const errors = scored.reduce((sum, p) => sum + p.errors, 0);
  const rate = (errors: number, chars: number) => chars ? `${number(Math.round(errors / chars * 10000) / 100)}%` : "—";
  const rows = visible.flatMap(doc =>
    doc.critical_fields.map(field => {
      const predicted = ["correct", "wrong", "inserted"].includes(field.status);
      const issue = doc.rerun?.same_field_values === false || doc.status !== "succeeded" || !doc.source_digest_matched ||
        ["wrong", "inserted", "missing"].includes(field.status) ||
        ["no_box", "low_overlap", "unmapped"].includes(field.location?.status ?? "") ||
        (predicted && (!field.verified_refs || field.verified_refs < field.evidence_refs));
      return { doc, field, issue };
    }).filter(row => !issuesOnly || row.issue),
  );

  return <section className="batch-diagnostics" aria-labelledby="bench-view">
    <h2 id="bench-view">{t("batchEval.title")}</h2>
    <p className="meta">{report.scope}</p>
    {report.batch.ocr && <BatchComparison report={report} reports={reports} initial={baseline} select={setSelected}/>}
    <div className="metrics-grid">
      {([
        ["batchEval.files", number(visible.length)],
        ["batchEval.normalized", `${number(fields.filter(f=>f.status==="correct").length)} / ${number(truth)}`],
        ["batchEval.strict", `${number(fields.filter(f=>f.strict_match).length)} / ${number(truth)}`],
      ] as const).map(([label, value]) => <div className="metric-card" key={label}>
        <div className="metric-top">{t(label)}</div><strong className="metric-value num">{value}</strong>
      </div>)}
      {hasLocations && <div className="metric-card"><div className="metric-top">{t("batchEval.locationRecall")}</div>
        <strong className="metric-value num">{eligible.filter(loc => loc.status === "matched").length} / {eligible.length}</strong>
        <small className="meta">{t("batchEval.locationScope", {n: eligible.length, total: locations.length})}</small>
      </div>}
    </div>
    <div className="panel section-panel">
      <div className="toolbar">
        <select id="review-sample" aria-label={t("batchEval.file")} value={selected} onChange={e => setSelected(e.target.value)}>
          <option value="">{t("batchEval.all")}</option>
          {files.map(doc => <option key={doc.sample}>{doc.sample}</option>)}
        </select>
        <label><input type="checkbox" checked={issuesOnly} onChange={e => setIssuesOnly(e.target.checked)}/> {t("batchEval.issues")}</label>
      </div>
      <div className="table-scroll"><table className="data" aria-label={t("batchEval.title")}>
        <thead><tr>{(["file", "field", "outcome", "evidence", "pages", ...(hasLocations ? ["lineOverlap" as const] : []), "reasons"] as const).map(k =>
          <th key={k}>{t(`batchEval.${k}`)}</th>)}</tr></thead>
        <tbody>{rows.map(({ doc, field, issue }) => <tr key={JSON.stringify([doc.sample, field.path])}>
          <th scope="row"><span className="mono">{doc.sample}</span><div className="meta">{doc.template}</div>
            {doc.rerun && <div className="meta">{t(doc.rerun.same_field_values ? "batchEval.rerunSame" : "batchEval.rerunChanged",
              { from: doc.rerun.from_revision, to: doc.rerun.to_revision })}</div>}
            {!doc.source_digest_matched && <div>{t("batchEval.digest")}</div>}
            {doc.status !== "succeeded" && <div>{doc.status}</div>}</th>
          <td>{field.path}</td>
          <td><span className={`status ${issue ? "warn" : "ok"}`}>{t(`batchEval.${field.status === "correct" && field.strict_match ? "exact" : field.status}`)}</span></td>
          <td>{field.verified_refs} / {field.evidence_refs}</td>
          <td>{field.evidence_pages.join(", ") || "—"}</td>
          {hasLocations && <td className="num">{field.location?.best_iou != null
            ? number(Math.round(field.location.best_iou * 1000) / 1000)
            : field.location ? t(`batchEval.loc.${field.location.status}`) : "—"}
            {field.cited_granularities?.length ? <div className="meta">{field.cited_granularities.join(", ")}</div> : null}
          </td>}
          <td>{field.reasons.map(reason => reviewReason(reason, t)).join(" · ") || "—"}</td>
        </tr>)}</tbody>
      </table></div>
      {hasLocations && <p className="meta">{t("batchEval.lineOverlapHelp")}</p>}
      {!rows.length && <p role="status">{t("batchEval.empty")}</p>}
      {pages.length > 0 && <details className="ocr-breakdown">
        <summary>{t("batchEval.cer")} · <strong>{rate(errors, chars)}</strong></summary>
        <p className="meta">{t("batchEval.cerHelp")}</p>
        <div className="table-scroll"><table className="data" aria-label={t("batchEval.cer")}>
          <thead><tr>{(["file", "pages", "characters", "substitutions", "deletions", "insertions", "cer"] as const).map(k =>
            <th key={k}>{t(`batchEval.${k}`)}</th>)}</tr></thead>
          <tbody>{pages.map(p => <tr key={JSON.stringify([p.sample, p.page])}>
            <th scope="row">{p.sample}</th><td>{p.page}</td><td>{number(p.reference_chars)}</td>
            <td>{number(p.substitutions)}</td><td>{number(p.deletions)}</td><td>{number(p.insertions)}</td>
            <td>{rate(p.errors, p.reference_chars)}</td>
          </tr>)}</tbody>
        </table></div>
      </details>}
      <details><summary>{t("batchEval.dataset")}</summary><code>{report.dataset}</code></details>
    </div>
  </section>;
}
