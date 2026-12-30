import { get } from "../api/client";
import { hasKey, useI18n } from "../i18n";
import { ErrorBanner, Loading, useAsync } from "./common";

export type RepairBox = [number, number, number, number];
export interface RepairLocation { target?: RepairBox | null; page: number; box: RepairBox | null }

interface Diagnosis {
  diagnosis_id: string;
  kind: string;
  page_index: number;
  region: RepairBox | null;
  observed_chars?:number;
}
interface Attempt {
  attempt_id: string;
  diagnosis_id: string;
  action: string;
  status: string;
  reason: string | null;
  engine: string | null;
  elapsed_ms: number | null;
  roi: RepairBox | null;
  input_revision_sha: string | null;
  candidate_count: number | null;
  raster?: {state:"response_recorded"|"reused"|"sent";variant:string;width:number;height:number;bytes:number};
  contract_line?:{width:number;height:number;scale:number;characters?:number|null;role?:"party_a"|"party_b"|null};
  render?: {base_dpi:number;dpi:number;domain:RepairBox};
  table_scope?: {inside_lines: number; excluded_lines: number};
  page_calls_left: number | null;
  evidence_change: Partial<Record<"covered_before" | "covered_after" | "filled_before" | "filled_after" | "row_coverage", number>>;
}
interface RepairReport {
  machine: {
    policy_version: string; exit_reason: string;
    diagnoses: Diagnosis[]; attempts: Attempt[]; skipped_steps: [string, string][];
  } | null;
}

export function RepairHistory({ jobId, attempt, sources, onLocate }: {
  jobId: string; attempt: number; sources: Set<number>; onLocate: (loc: RepairLocation) => void;
}) {
  const { t, locale } = useI18n();
  const report = useAsync(signal => get<RepairReport>(
    `/api/v1/jobs/${encodeURIComponent(jobId)}/repairs?detail=summary&attempt=${attempt}`, signal,
  ).then(r => r.data), [jobId, attempt]);
  const label = (value: string) => {
    const key = `repair.${value}`;
    if (hasKey(key)) return t(key);
    return value.split(":").map(part => {
      const segment = `repair.${part}`;
      return hasKey(segment) ? t(segment) : part;
    }).join(" · ");
  };
  if (report.error) return <ErrorBanner error={report.error} onRetry={report.reload}/>;
  if (!report.data) return <Loading/>;
  const machine = report.data.machine;
  if (!machine) return <p>{t("repair.noRecord")}</p>;
  const attempts = new Map<string, Attempt[]>();
  for (const a of machine.attempts) {
    if (!attempts.has(a.diagnosis_id)) attempts.set(a.diagnosis_id, []);
    attempts.get(a.diagnosis_id)!.push(a);
  }
  const skipped = new Map<string, string[]>();
  for (const [id, code] of machine.skipped_steps) {
    if (!skipped.has(id)) skipped.set(id, []);
    skipped.get(id)!.push(code);
  }
  const percent = new Intl.NumberFormat(locale, { style: "percent", maximumFractionDigits: 1 });
  return <section className="repair-history" aria-label={t("repair.history")}>
    <h4>{t("repair.history")}</h4>
    <p>{label(machine.exit_reason)} <span className="meta mono">{machine.policy_version}</span></p>
    {machine.diagnoses.map(d => <article key={d.diagnosis_id}>
      <header><strong>{label(d.kind)}</strong>
        {sources.has(d.page_index)
          ? <button type="button" onClick={() => onLocate({ page: d.page_index, box: d.region })}>
            {t("process.openPage", { n: d.page_index + 1 })}</button>
          : <span>{t("workbench.page", { n: d.page_index + 1 })}</span>}
      </header>
      {(attempts.get(d.diagnosis_id) ?? []).map(a => {
        const delta = a.evidence_change;
        return <div className="repair-attempt" key={a.attempt_id}>
          <strong>{label(a.action)}</strong> <span className={`status ${a.status === "accepted" ? "ok" : "warn"}`}>{label(a.status)}</span>
          {a.contract_line && <div className="repair-line-check">
            <span>{t("repair.scanInput",{n:percent.format(a.contract_line.scale)})} · {a.contract_line.width} × {a.contract_line.height} px</span>
            {a.contract_line.role&&a.contract_line.characters&&d.observed_chars&&<strong>
              {t(`study.${a.contract_line.role}`)} · {t("repair.characterChange",{n:d.observed_chars,c:a.contract_line.characters})}
            </strong>}
          </div>}
          {a.raster && a.roi && <div className="roi-receipt" data-state={a.raster.state}>
            <header><strong>{label("raster."+a.raster.variant)}</strong>
              <span>{label("raster."+a.raster.state)}</span></header>
            <div><span>{t("repair.pageCrop")}</span>
              <b>{a.roi[2]-a.roi[0]} × {a.roi[3]-a.roi[1]} px</b></div>
            <div><span>{t("repair.engineRaster")}</span>
              <b>{a.raster.width} × {a.raster.height} px</b>
              <small>{new Intl.NumberFormat(locale).format(a.raster.bytes)} B</small></div>
          </div>}
          {a.reason && <p>{label(a.reason)}</p>}
          {a.engine && <span className="meta">{a.engine}{a.elapsed_ms != null && ` · ${a.elapsed_ms} ms`}</span>}
          {a.render && <p className="num">PDF · {a.render.base_dpi} → {a.render.dpi} DPI · {a.render.domain[2]} × {a.render.domain[3]} px</p>}
          {delta.covered_before != null && delta.covered_after != null &&
            <p>{t("repair.coverage")} {percent.format(delta.covered_before)} → {percent.format(delta.covered_after)}</p>}
          {delta.row_coverage != null &&
            <p>{t("repair.rowCoverage")} {percent.format(delta.row_coverage)}</p>}
          {delta.filled_before != null && delta.filled_after != null &&
            <p>{t("repair.cells")} {delta.filled_before} → {delta.filled_after}</p>}
          {a.table_scope && <div className="repair-scope">
            <span>{t("repair.inside", {n:a.table_scope.inside_lines})}</span>
            <span>{t("repair.excluded", {n:a.table_scope.excluded_lines})}</span>
            <p>{t("repair.boundary")}</p>
          </div>}
          {a.input_revision_sha && <details><summary>{t("repair.receipt")}</summary>
            <dl><dt>{t("repair.input")}</dt><dd className="mono">{a.input_revision_sha}</dd>
              <dt>{t("repair.outputs")}</dt><dd>{a.candidate_count ?? "—"}</dd>
              <dt>{t("repair.remaining")}</dt><dd>{a.page_calls_left ?? "—"}</dd>
            </dl></details>}
          {a.roi && sources.has(d.page_index) && <>
            <button type="button" onClick={() => onLocate({ page: d.page_index, box: a.roi, target: d.region })}>
              {t(a.status === "skipped" ? "repair.plannedCrop" : "repair.crop")}
            </button>
            {d.region && <div className="repair-legend">
              <span>{t("repair.target")}</span><span>{t("repair.context")}</span>
            </div>}
          </>}
        </div>;
      })}
      {skipped.has(d.diagnosis_id) && <details><summary>{t("repair.skippedActions")}</summary>
        {skipped.get(d.diagnosis_id)?.map(code => <p key={code}>{code.split(":").map(label).join(" · ")}</p>)}
      </details>}
    </article>)}
  </section>;
}
