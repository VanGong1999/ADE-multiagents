import { ExtractionStudy } from "./ExtractionStudy";
import { ReceiptBenchmark } from "./ReceiptBenchmark";
import { PairedOcr } from "./PairedOcr";
import { useRef, useState, type ChangeEvent } from "react";

import { BatchDiagnostics } from "./BatchDiagnostics";
import { assertSession, get, qs, request, sessionGeneration } from "../api/client";
import type {
  ArenaRow,
  ArenaView,
  BatchArenaView,
  BenchmarkMeta,
  CostAxis,
  QualityAxis,
} from "../api/types";
import { Empty, ErrorBanner, Loading, useAsync } from "../components/common";
import { useI18n } from "../i18n";
import type { MessageKey } from "../i18n/messages";
import { useSession } from "../session";

const QUALITY: QualityAxis[] = [
  "field_em",
  "critical_em",
  "teds",
  "grounded_f1",
];
const COST: CostAxis[] = ["latency_p50", "latency_p95", "invocations"];
const MAX_BYTES = 5_000_000;
const W = 420;
const H = 220;
const PAD = 36;

const fmt = (v: number | null | undefined, digits = 3) =>
  v === null || v === undefined ? "—" : v.toFixed(digits);

function Scatter({
  rows,
  q,
  c,
}: {
  rows: ArenaRow[];
  q: QualityAxis;
  c: CostAxis;
}) {
  const { t } = useI18n();
  const pts = rows.filter((r) => r.quality[q] !== null && r.cost[c] !== null);
  if (!pts.length) return <Empty>{t("bench.noPoints")}</Empty>;
  const xs = pts.map((r) => r.cost[c] as number);
  const ys = pts.map((r) => r.quality[q] as number);
  const [x0, x1] = [Math.min(0, ...xs), Math.max(...xs) || 1];
  const [y0, y1] = [Math.min(...ys, 0), Math.max(...ys, 1)];
  const sx = (v: number) => PAD + ((v - x0) / (x1 - x0 || 1)) * (W - 2 * PAD);
  const sy = (v: number) =>
    H - PAD - ((v - y0) / (y1 - y0 || 1)) * (H - 2 * PAD);
  const front = pts
    .filter((r) => r.pareto)
    .sort((a, b) => (a.cost[c] as number) - (b.cost[c] as number));
  return (
    <svg
      viewBox={`0 0 ${W} ${H}`}
      role="img"
      aria-label={t("bench.plot", {
        q: t(`bench.q.${q}` as MessageKey),
        c: t(`bench.c.${c}` as MessageKey),
      })}
      className="bench-plot"
      style={{ width: "100%", maxWidth: W }}
    >
      <line
        x1={PAD}
        y1={H - PAD}
        x2={W - PAD}
        y2={H - PAD}
        stroke="currentColor"
        opacity={0.4}
      />
      <line
        x1={PAD}
        y1={PAD}
        x2={PAD}
        y2={H - PAD}
        stroke="currentColor"
        opacity={0.4}
      />
      <text x={W - PAD} y={H - 8} textAnchor="end" fontSize={11}>
        {t(`bench.c.${c}` as MessageKey)} →
      </text>
      <text x={8} y={PAD - 12} fontSize={11}>
        ↑ {t(`bench.q.${q}` as MessageKey)}
      </text>
      {front.length > 1 ? (
        <polyline
          points={front
            .map(
              (r) => `${sx(r.cost[c] as number)},${sy(r.quality[q] as number)}`,
            )
            .join(" ")}
          fill="none"
          stroke="var(--action)"
          strokeDasharray="4 3"
        />
      ) : null}
      {pts.map((r) => (
        <g
          key={r.condition}
          data-condition={r.condition}
          data-pareto={r.pareto}
        >
          <circle
            cx={sx(r.cost[c] as number)}
            cy={sy(r.quality[q] as number)}
            r={r.pareto ? 6 : 4}
            fill={r.pareto ? "var(--action)" : "var(--text-2)"}
          />
          <text
            x={sx(r.cost[c] as number) + 8}
            y={sy(r.quality[q] as number) - 6}
            fontSize={11}
          >
            {r.condition}
          </text>
        </g>
      ))}
    </svg>
  );
}

function Arena({ id, reports, baseline }: { id: string; reports: BenchmarkMeta[]; baseline: string }) {
  const { t, dateTime } = useI18n();
  const [q, setQ] = useState<QualityAxis>("field_em");
  const [c, setC] = useState<CostAxis>("latency_p50");
  const v = useAsync(
    (s) =>
      get<ArenaView | BatchArenaView>(
        `/api/v1/benchmarks/${encodeURIComponent(id)}${qs({ quality: q, cost: c })}`,
        s,
      ),
    [id, q, c],
  );
  if (v.error) return <ErrorBanner error={v.error} onRetry={v.reload} />;
  if (!v.data) return <Loading />;
  const a = v.data.data;
  if ("batch" in a) return <BatchDiagnostics report={a} reports={reports} baseline={baseline} />;
  const criticalFields = a.conditions.flatMap(row =>
    (row.critical_test_fields ?? []).map(field => ({ ...field, condition: row.condition })),
  );
  const notRun = Object.entries(a.not_run);
  return (
    <section aria-labelledby="bench-view">
      <h2 id="bench-view">{a.dataset}</h2>
      <p className="meta">
        {t("bench.scope")}: {a.scope ?? "—"} ·{" "}
        {a.generated_at ? dateTime(a.generated_at) : "—"}
      </p>
      <div
        className="row"
        style={{ display: "flex", gap: 12, flexWrap: "wrap" }}
      >
        <label>
          {t("bench.quality")}{" "}
          <select
            id="bench-q"
            value={q}
            onChange={(e) => setQ(e.target.value as QualityAxis)}
          >
            {QUALITY.map((m) => (
              <option key={m} value={m}>
                {t(`bench.q.${m}` as MessageKey)}
              </option>
            ))}
          </select>
        </label>
        <label>
          {t("bench.cost")}{" "}
          <select
            id="bench-c"
            value={c}
            onChange={(e) => setC(e.target.value as CostAxis)}
          >
            {COST.map((m) => (
              <option key={m} value={m}>
                {t(`bench.c.${m}` as MessageKey)}
              </option>
            ))}
          </select>
        </label>
      </div>
      <Scatter rows={a.conditions} q={a.axes.quality} c={a.axes.cost} />
      <div style={{ overflowX: "auto" }}>
        <table className="data" aria-label={t("bench.conditions")}>
          <thead>
            <tr>
              <th scope="col">{t("bench.condition")}</th>
              <th scope="col">{t("bench.docs")}</th>
              <th scope="col">
                {t(`bench.q.${a.axes.quality}` as MessageKey)}
              </th>
              <th scope="col">CER</th>
              <th scope="col">{t(`bench.c.${a.axes.cost}` as MessageKey)}</th>
              <th scope="col">{t("bench.criticalWrong")}</th>
              <th scope="col">{t("bench.pareto")}</th>
            </tr>
          </thead>
          <tbody>
            {a.conditions.map((r) => (
              <tr key={r.condition} data-condition={r.condition}>
                <td className="mono">{r.condition}</td>
                <td>
                  {r.documents} / {r.pages ?? "—"}
                </td>
                <td>
                  {r.has_ground_truth ? (
                    fmt(r.quality[a.axes.quality])
                  ) : (
                    <span className="meta">{t("bench.noTruth")}</span>
                  )}
                </td>
                <td>{r.has_ground_truth ? fmt(r.quality.cer) : "—"}</td>
                <td>
                  {fmt(
                    r.cost[a.axes.cost],
                    a.axes.cost === "invocations" ? 0 : 2,
                  )}
                </td>
                <td>{r.critical_auto_accepted_wrong ?? "—"}</td>
                <td>
                  {r.pareto ? (
                    <span className="status ok">{t("bench.onFront")}</span>
                  ) : (
                    "—"
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {criticalFields.length > 0 && (
        <section aria-labelledby="critical-field-heading">
          <h3 id="critical-field-heading">{t("bench.criticalTestFields")}</h3>
          <div style={{ overflowX: "auto" }}>
            <table className="data" aria-labelledby="critical-field-heading">
              <thead><tr>
                {(["condition", "fieldPath", "strictMatch", "normalizedOnly", "wrong", "missing", "inserted"] as const)
                  .map(key => <th key={key} scope="col">{t(`bench.${key}`)}</th>)}
              </tr></thead>
              <tbody>{criticalFields.map(row => (
                <tr key={JSON.stringify([row.condition, row.path])}>
                  <td>{row.condition}</td><th scope="row" className="mono">{row.path}</th>
                  <td>{row.strict_match}</td><td>{row.normalized_only_match}</td>
                  <td>{row.wrong}</td><td>{row.missing}</td><td>{row.inserted}</td>
                </tr>
              ))}</tbody>
            </table>
          </div>
        </section>
      )}
      <h3>{t("bench.comparisons")}</h3>
      {a.comparison_note ? <p className="meta">{a.comparison_note}</p> : null}
      {a.comparisons.length ? (
        <div style={{ overflowX: "auto" }}>
          <table className="data" aria-label={t("bench.comparisons")}>
            <thead>
              <tr>
                <th scope="col">{t("bench.pair")}</th>
                <th scope="col">{t("bench.metric")}</th>
                <th scope="col">Δ</th>
                <th scope="col">95% CI</th>
                <th scope="col">n</th>
                <th scope="col">{t("bench.verdict")}</th>
              </tr>
            </thead>
            <tbody>
              {a.comparisons.map((k) => (
                <tr key={k.id}>
                  <td className="mono">
                    {k.a ?? "—"} → {k.b ?? "—"}
                  </td>
                  <td>{k.metric ?? "—"}</td>
                  <td>{fmt(k.absolute_change)}</td>
                  <td>
                    {k.ci95 ? `[${fmt(k.ci95[0])}, ${fmt(k.ci95[1])}]` : "—"}
                  </td>
                  <td>{k.n_clusters ?? "—"}</td>
                  <td>{k.status ?? "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <Empty />
      )}
      {notRun.length ? (
        <>
          <h3>{t("bench.notRun")}</h3>
          <ul className="meta">
            {notRun.map(([k, why]) => (
              <li key={k}>
                <code>{k}</code>:{" "}
                {typeof why === "string" ? why : JSON.stringify(why)}
              </li>
            ))}
          </ul>
        </>
      ) : null}
      <h3>{t("bench.rerun")}</h3>
      <pre
        className="mono"
        aria-label={t("bench.rerun")}
        style={{ whiteSpace: "pre-wrap", wordBreak: "break-all" }}
      >
        {a.rerun.command}
      </pre>
      <p className="meta">
        commit <code>{a.rerun.commit}</code>
        {a.rerun.dirty ? ` · ${t("bench.dirty")}` : ""}
        {a.rerun.seed !== null ? ` · seed ${a.rerun.seed}` : ""}
      </p>
    </section>
  );
}

export default function Benchmarks() {
  const { t, dateTime, locale } = useI18n();
  const { can } = useSession();
  const list = useAsync(
    (s) =>
      get<{ benchmarks: BenchmarkMeta[] }>("/api/v1/benchmarks", s).then(
        (r) => r.data.benchmarks,
      ),
    [],
  );
  const [baseline, setBaseline] = useState("");
  const [selected, setSelected] = useState<string | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [tooBig, setTooBig] = useState(false);
  const current = selected ?? list.data?.[0]?.benchmark_id ?? null;

  const fileInput = useRef<HTMLInputElement>(null);
  const importing = useRef(false);
  const [busy, setBusy] = useState(false);
  const importReport = async (read: () => Promise<string>, prior?: () => Promise<string>) => {
    if (importing.current) return;
    importing.current = true;
    const generation = sessionGeneration();
    setBusy(true);
    setError(null);
    setTooBig(false);
    try {
      let compare = "";
      if (prior) {
        const previous = await prior();
        assertSession(generation);
        compare = (await request<BenchmarkMeta>("POST", "/api/v1/benchmarks", {rawJson: previous})).data.benchmark_id;
        list.reload();
      }
      const rawJson = await read();
      assertSession(generation);
      const r = await request<BenchmarkMeta>("POST", "/api/v1/benchmarks", { rawJson });
      setBaseline(compare);
      setSelected(r.data.benchmark_id);
      list.reload();
    } catch (err) {
      if (generation === sessionGeneration()) setError(err);
    } finally {
      importing.current = false;
      setBusy(false);
    }
  };
  const onFile = (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;
    if (file.size > MAX_BYTES) { setError(null); setTooBig(true); return; }
    void importReport(() => file.text());
  };
  const [example,setExample]=useState("table");
  const loadPair = () => example==="spacing" ? importReport(
    async () => (await import("../../../docs/audit/evidence/phase-32/after-913.json?raw")).default,
    async () => (await import("../../../docs/audit/evidence/phase-32/before-913.json?raw")).default,
  ) : importReport(
    async () => (await import("../../../docs/audit/evidence/phase-29/after-42.json?raw")).default,
    async () => (await import("../../../docs/audit/evidence/phase-29/before-42.json?raw")).default,
  );
  const loadExample = () => importReport(async () =>
    (await import("../../../docs/audit/evidence/phase-22/batch-eval.json?raw")).default,
  );

  return (
    <>
      <div className="page-heading"><div><h1>{t("bench.title")}</h1><p>{t("bench.help")}</p></div>
        {can("benchmarks:import") && <div className="bench-imports" aria-busy={busy}>
          <button type="button" onClick={() => void loadExample()} disabled={busy}>{t("batchEval.loadExample")}</button>
          <select aria-label={t("compare.example")} disabled={busy} value={example} onChange={e=>setExample(e.target.value)}>
            <option value="table">{t("compare.tableExample")}</option>
            <option value="spacing">{t("compare.spacingExample")}</option>
          </select>
          <button type="button" onClick={() => void loadPair()} disabled={busy}>{t("compare.demo")}</button>
          <button type="button" className="primary" onClick={() => fileInput.current?.click()} disabled={busy}>{t("bench.import")}</button>
          <input id="bench-file" ref={fileInput} type="file" hidden aria-label={t("bench.import")}
            accept="application/json,.json" onChange={onFile}/>
        </div>}
      </div>
      <PairedOcr/>
      <ExtractionStudy/>
      <ReceiptBenchmark/>
      {tooBig ? (
        <div className="banner err" role="alert">
          {t("bench.tooBig")}
        </div>
      ) : null}
      {error ? <ErrorBanner error={error} /> : null}
      {list.error ? (
        <ErrorBanner error={list.error} onRetry={list.reload} />
      ) : null}
      {list.loading && !list.data ? <Loading /> : null}
      {list.data && !list.data.length ? (
        <Empty>{t("bench.empty")}</Empty>
      ) : null}
      {list.data?.length ? (
        <p>
          <label htmlFor="bench-pick">{t("bench.pick")}</label>{" "}
          <select
            id="bench-pick"
            value={current ?? ""}
            onChange={(e) => {setBaseline(""); setSelected(e.target.value);}}
          >
            {list.data.map((b) => (
              <option key={b.benchmark_id} value={b.benchmark_id} title={b.scope ?? b.dataset}>
                {b.ocr_metric
                  ? `${b.benchmark_id} · CER ${b.micro_cer == null ? "—" : b.micro_cer.toLocaleString(locale,{style:"percent",maximumFractionDigits:2})} · ${t("batchEval.dataset")} ${b.dataset.slice(0,10)}`
                  : `${b.conditions.length ? b.dataset : b.scope ?? b.dataset} · ${b.generated_at ? dateTime(b.generated_at) : b.benchmark_id}`}
              </option>
            ))}
          </select>
        </p>
      ) : null}
      {current ? <Arena key={current + baseline} id={current} reports={list.data ?? []} baseline={baseline} /> : null}
    </>
  );
}
