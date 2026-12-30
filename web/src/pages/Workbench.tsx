import {sourceRoutes, type SourceTarget} from "../components/sourceConflict";
import {SourceReview} from "../components/SourceReview";
import {IdentityReviewPath, identityIssue} from "../components/IdentityReviewPath";
import {AmountReviewPath} from "../components/AmountReviewPath";
import {lineReadings, pageCounts, type ComparisonKind} from "../components/readingRows";
import {FieldReadings} from "../components/FieldReadings";
import { invoiceNotice } from "../components/reviewCandidates";
import { FirstReadPages } from "../components/FirstReadPages";
import {CellContext} from "../components/CellContext";
import {TableGuide,useTableGuide} from "../components/TableGuide";
import {transcriptRows} from "../components/evidenceIndex";
import {LocalReread} from "../components/LocalReread";
import {tableIndex,cellStatus,placeCells,displayRow} from "../components/tableIndex";
import {LineReadings} from "../components/LineReadings";
import { SourceLines, reviewedGross, sourceLocations } from "../components/SourceLines";
import {DeskewCompare} from "../components/DeskewCompare";
import {PageLanguage} from "../components/PageLanguage";
import { OrientationDetails } from "../components/OrientationDetails";
import { PageTurns, type PreviewTurns } from "../components/PageTurns";
import { SplitRecords } from "../components/SplitRecords";
import { TemplateRoute, useTemplateName } from "../components/TemplateRoute";
import { ReceiptCheck } from "../components/ReceiptCheck";
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
  type PointerEvent as ReactPointerEvent,
} from "react";

import { ApiError, assertSession, sessionGeneration, artifactUrl, get, post, qs, releaseBlob } from "../api/client";
import type { Atom, Evidence, Field, JobDetail, JobResult, JobResultResponse, Page, Point, Reading, RevisionCompare, Trace, TraceNode } from "../api/types";
import { exportFormats, type ExportFormat } from "../api/exportFormats";
import { Icon } from "../components/Icon";
import { ErrorBanner, Loading, Status, useAsync, Value } from "../components/common";
import DocumentEvidence from "../components/DocumentEvidence";
import ParsedPage from "../components/ParsedPage";
import { PageCanvas, type Highlight, type Rotation } from "../components/PageCanvas";
import { ReviewPanel, type Locate } from "../components/ReviewPanel";
import { ReviewPagination, useReviewPage } from "../components/useReviewPage";
import { TraceVerification } from "../components/TraceVerification";
import { AmountQueue } from "../components/AmountQueue";
import { BatchSwitcher } from "../components/BatchSwitcher";
import { RunProgress } from "../components/RunProgress";
import { StopGuidance } from "../components/BatchProgress";
import { CriticalChecks } from "../components/CriticalChecks";
import { AgentFlow, latestSteps, RetrySummary } from "../components/AgentFlow";
import { StageReceipts } from "../components/StageReceipts";
import { RepairHistory, type RepairLocation } from "../components/RepairHistory";
import { MAX_RECONNECTS, useJobStream } from "../components/useJobStream";
import type { MessageKey } from "../i18n/messages";
import { hasKey, useI18n } from "../i18n";
import { reviewReason, reviewTarget } from "../i18n/reviewReason";
import { go, href } from "../router";
import { useSession } from "../session";

// Match the even-odd rule used by the source lookup API, in original render pixels.
function containsPoint(polygon: Point[], [x, y]: Point): boolean {
  let inside = false;
  for (const [index, [x1, y1]] of polygon.entries()) {
    const [x2, y2] = polygon[(index + 1) % polygon.length]!;
    if ((y1 > y) !== (y2 > y) && x < x1 + (y - y1) * (x2 - x1) / (y2 - y1)) inside = !inside;
  }
  return inside;
}

type Tab = "fields" | "parsed" | "text" | "tables" | "json" | "timeline" | "reviews" | "revisions";
const TABS: Tab[] = ["fields", "text", "parsed", "tables", "json", "timeline", "reviews", "revisions"];
type Pane = "source" | "fields" | "process";

function evidenceLabel(value: string, t: (key: MessageKey) => string): string {
  const key = `flow.${value}`;
  return hasKey(key) ? t(key) : value;
}

interface Variant {
  artifactId: string;
  pageIndex: number;
  transformed: boolean;
}

interface Selection {
  field: string | null;
  atom: string | null;
  located?: Locate & {transcript?:string};
  span?: Evidence["text_span"];
}

function fieldLabel(field: Field) {
  return field.provenance?.label ?? field.review?.source_provenance?.label;
}

function fieldStatus(field: Field) {
  if (!field.review) return field.disposition;
  return {accept: "confirmed", correct: "corrected", reject: "rejected"}[field.review.decision];
}

const NEEDS_ATTENTION = new Set(["needs_review", "provisional", "missing", "unreadable", "rejected", "unsupported"]);
const RESOLVED = new Set(["accepted", "corrected", "confirmed"]);
const ROW = 56;
const THUMB_CACHE = 60;
const THUMB_CONCURRENCY = 4;
const THUMB_SETTLE_MS = 150;

/** Thumbnails for the rows currently in the window only, after scrolling settles; bounded concurrency
 * and an LRU of blob URLs that are released on eviction and unmount, so 500+ page documents stay flat. */
function useThumbnails(ids: (string | null)[]): Map<string, string> {
  const cache = useRef(new Map<string, string>());
  const [, bump] = useState(0);
  const key = ids.filter(Boolean).join(",");
  useEffect(() => {
    const ctl = new AbortController();
    const want = key ? key.split(",") : [];
    const timer = window.setTimeout(() => {
      const queue = want.filter((id) => !cache.current.has(id));
      const worker = async () => {
        for (let id = queue.shift(); id !== undefined && !ctl.signal.aborted; id = queue.shift()) {
          try {
            const url = await artifactUrl(id, ctl.signal);
            if (ctl.signal.aborted) {
              releaseBlob(url);
              return;
            }
            cache.current.set(id, url);
            for (const old of cache.current.keys()) {
              if (cache.current.size <= THUMB_CACHE) break;
              if (want.includes(old)) continue;
              releaseBlob(cache.current.get(old) ?? "");
              cache.current.delete(old);
            }
            bump((n) => n + 1);
          } catch {
            // a missing render keeps the text-only row
          }
        }
      };
      for (let i = 0; i < THUMB_CONCURRENCY; i++) void worker();
    }, THUMB_SETTLE_MS);
    return () => {
      window.clearTimeout(timer);
      ctl.abort();
    };
  }, [key]);
  useEffect(() => {
    const c = cache.current;
    return () => {
      for (const url of c.values()) releaseBlob(url);
      c.clear();
    };
  }, []);
  return cache.current;
}
const ZOOMS = [0.25, 0.33, 0.5, 0.67, 0.8, 1, 1.25, 1.5, 2, 3];

function typingTarget(el: EventTarget | null): boolean {
  return el instanceof HTMLElement && (el.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(el.tagName));
}

/** Windowed page list so documents with hundreds of pages render a constant number of rows. */
function PageList({ pages, current, open, onSelect }: { pages: Page[]; current: number; open: boolean; onSelect: (i: number) => void }) {
  const { t } = useI18n();
  const ref = useRef<HTMLDivElement>(null);
  const [top, setTop] = useState(0);
  const [height, setHeight] = useState(600);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const ro = new ResizeObserver(() => setHeight(el.clientHeight));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const y = current * ROW;
    if (y < el.scrollTop || y + ROW > el.scrollTop + el.clientHeight) el.scrollTop = Math.max(0, y - ROW * 2);
  }, [current]);
  const first = Math.max(0, Math.floor(top / ROW) - 5);
  const last = Math.min(pages.length, Math.ceil((top + height) / ROW) + 5);
  const thumbs = useThumbnails(pages.slice(first, last).map((p) => p.render_artifact_id));
  return (
    <div className={open ? "wb-pages open" : "wb-pages"} id="wb-pages" ref={ref} onScroll={(e) => setTop(e.currentTarget.scrollTop)} aria-label={t("workbench.pages")}>
      <div style={{ height: pages.length * ROW, position: "relative" }}>
        {pages.slice(first, last).map((p) => (
          <button
            key={p.page_index}
            type="button"
            style={{ position: "absolute", top: p.page_index * ROW, height: ROW }}
            aria-current={p.page_index === current ? "true" : undefined}
            onClick={() => onSelect(p.page_index)}
          >
            <span className="thumb" aria-hidden="true">
              {p.render_artifact_id && thumbs.get(p.render_artifact_id) ? (
                <img src={thumbs.get(p.render_artifact_id)} alt="" />
              ) : null}
            </span>
            <span className="label">
              {t("workbench.page", { n: p.page_index + 1 })}
              {p.printed_label ? <span className="meta"> · {p.printed_label}</span> : null}
            </span>
            {p.outcome && p.outcome !== "ok" ? <Status value={p.outcome === "failed" ? "failed" : p.outcome} /> : null}
          </button>
        ))}
      </div>
    </div>
  );
}

function FieldDetail({
  atoms, active, identity, activeSpan, page, readingRows, locateReading,
  field,
  fields,
  onSelectField,
  pages,
  variant,
  onEvidence,
  onOriginal,
  onVariant,
}: {
  field: Field;
  atoms: ReadonlyMap<string, Atom>;
  active: string | null;
  activeSpan?: Evidence["text_span"];
  identity: Pick<JobResult,"document_id"|"revision">;
  readingRows: ReturnType<typeof lineReadings>;
  locateReading:(atom:string|null,c:Reading)=>void;
  page:number;
  fields: Field[];
  onSelectField: (f: Field) => void;
  pages: Page[];
  variant: Variant | null;
  onOriginal: (ev: Evidence) => void;
  onEvidence: (i: number) => void;
  onVariant: (v: Variant | null) => void;
}) {
  const { t, number } = useI18n();
  const verified = new Set(sourceLocations(field,atoms,identity).map(row=>row.ev));
  const engineImage = (ev: Evidence): string | null => {
    const render = pages.find((p) => p.page_index === ev.page_index)?.render_artifact_id ?? null;
    return ev.artifact_id && ev.artifact_id !== render ? ev.artifact_id : null;
  };
  return (
    <div className="detail" aria-live="polite">
      <h3>
        {t("workbench.selected")}: {fieldLabel(field) && <span>{fieldLabel(field)} </span>}
        <span className="mono">{field.name}</span>
      </h3>
      <dl className="kv">
        <dt>{t("workbench.value")}</dt>
        <dd>
          <Value v={field.normalized} />
          {field.unit ? <span className="meta"> {field.unit}</span> : null}
        </dd>
        <dt>{t("workbench.raw")}</dt>
        <dd>
          <Value v={field.review ? field.review.source_raw : field.raw} />
          {field.review?.visual_region && <div className="meta">
            {t("review.visual",{n:field.review.visual_region.page_index+1})}
          </div>}
          {field.review?.source_evidence?.map((ev, i) => (
            <div key={i}>
              <button type="button" className="link" onClick={() => onOriginal(ev)}>
                {t("workbench.originalPage", { n: ev.page_index + 1 })}
              </button>
            </div>
          ))}
          {field.unsupported_value !== undefined ? (
            <div className="banner warn">{t("workbench.unsupportedValue", { v: field.unsupported_value })}</div>
          ) : null}
        </dd>
        <dt>{t("jobs.status")}</dt>
        <dd>
          <Status kind="disposition" value={fieldStatus(field)} />
          {field.critical ? <span className="meta"> · {t("workbench.critical")}</span> : null}
        </dd>
        {field.review && <>
          <dt>{t("review.history")}</dt>
          <dd>{t(`review.${field.review.decision}`)} · <span className="mono">{field.review.by}</span></dd>
        </>}
        {field.derivation ? (
          <>
            <dt>{t("workbench.calculatedAtExtraction")}</dt>
            <dd>
              <strong className="num">{field.derivation.computed}</strong> {field.unit}
              <div className="meta">{t(`workbench.formula.${field.derivation.kind}`)}</div>
              <ul className="formula-inputs">
                {field.derivation.inputs.map((path, index) => {
                  const input = fields.find(item => item.path === path);
                  return <li key={index}>
                    {input ? <button type="button" className="link" onClick={() => onSelectField(input)}>
                      {fieldLabel(input) || input.path}
                    </button> : path}
                  </li>;
                })}
              </ul>
            </dd>
          </>
        ) : null}
        {field.role ? (
          <>
            <dt>{t("workbench.role")}</dt>
            <dd className="mono">{field.role}</dd>
          </>
        ) : null}
        {field.reasons.length ? (
          <>
            <dt>{t("workbench.reasons")}</dt>
            <dd title={field.reasons.join(", ")}>{field.reasons.map(r => reviewReason(r, t)).join(" · ")}</dd>
          </>
        ) : null}
      </dl>
      <FieldReadings key={JSON.stringify([identity.document_id,identity.revision,field.path])}
        field={field} atoms={atoms} identity={identity} rows={readingRows} active={active} locate={locateReading}/>
      <SourceLines field={field} atoms={atoms} active={active} activeSpan={activeSpan} page={page} identity={identity} onLocate={onOriginal} />
      {field.review?.decision !== "reject" && (
        <h3 style={{ marginTop: 8 }}>
          {t(field.review?.decision === "correct" ? "workbench.correctedEvidence" : "workbench.evidence")}
        </h3>
      )}
      {!field.evidence.length && field.review?.decision !== "reject" && (
        <div className="banner warn">
          {t(field.review?.decision === "correct" ? "workbench.unmatchedCorrection" : "workbench.noEvidence")}
        </div>
      )}
      <ul className="hits">
        {field.evidence.map((ev, i) => (
          <li key={`${ev.atom_id}-${i}`}>
            <button type="button" className="link" onClick={() => onEvidence(i)}>
              {t("workbench.page", { n: ev.page_index + 1 })}
              {field.review?.amount_pair && <> · {t(i?"review.tailRow":"review.headRow")}</>}
            </button>{" "}
            <span className="meta">
              {t("workbench.granularity")}: {evidenceLabel(ev.granularity, t)} · {t("workbench.localization")}: {evidenceLabel(ev.localization, t)}
            </span>
            {!ev.polygon ? (
              <div className="banner warn">
                {t("workbench.noBox", { reason: evidenceLabel(ev.localization, t), page: ev.page_index + 1 })}
              </div>
            ) : null}
            {engineImage(ev) ? (
              <div>
                {variant?.artifactId === engineImage(ev) ? (
                  <button type="button" className="link" onClick={() => onVariant(null)}>
                    {t("workbench.variantHide")}
                  </button>
                ) : (
                  <button
                    type="button"
                    className="link"
                    onClick={() =>
                      onVariant({
                        artifactId: engineImage(ev) ?? "",
                        pageIndex: ev.page_index,
                        transformed: Boolean(ev.transform_chain_id),
                      })
                    }
                  >
                    {t("workbench.variantShow")}
                  </button>
                )}
              </div>
            ) : null}
          </li>
        ))}
      </ul>
      <details className="expert">
        <summary>{t("workbench.expert")}</summary>
        <dl className="kv">
          <dt>{t("workbench.pCorrect")}</dt>
          <dd className="num">
            {field.p_correct === null ? t("workbench.uncalibrated") : number(Math.round(field.p_correct * 1000) / 1000)}
          </dd>
          <dt>{t("workbench.sources")}</dt>
          <dd className="mono">{field.sources.length ? field.sources.join(", ") : "—"}</dd>
          <dt>{t("workbench.provenance")}</dt>
          <dd className="mono">
            {field.provenance
              ? [
                  field.provenance.kind,
                  field.provenance.normalizer,
                  field.provenance.precision,
                  fieldLabel(field),
                  field.provenance.provider,
                ]
                  .filter(Boolean)
                  .join(" · ")
              : "—"}
          </dd>
          {field.evidence.map((ev, i) => (
            <div key={`ev-${i}`} style={{ display: "contents" }}>
              <dt>{t("workbench.evidence")} {i + 1}</dt>
              <dd className="mono">
                {[ev.atom_id, ev.candidate_id, ev.artifact_id, ev.transform_chain_id].filter(Boolean).join(" · ")}
              </dd>
            </div>
          ))}
        </dl>
        <h3>{t("workbench.alternatives")}</h3>
        {field.alternatives.length === 0 ? (
          <p className="meta">—</p>
        ) : (
          <table className="data">
            <tbody>
              {field.alternatives.map((a,i) => (
                <tr key={`${i}-${a.atom_id}`}>
                  <td>
                    <button type="button" className="link"
                      disabled={!a.citation || !verified.has(a.citation)}
                      onClick={() => a.citation && verified.has(a.citation) && onOriginal(a.citation)}>
                      {invoiceNotice(field.reasons,a) && <small>{t(invoiceNotice(field.reasons,a)!)} · </small>}
                      <Value v={a.value ?? a.raw} />
                      {a.value == null && <small> · {t("review.noStandard")}</small>}
                    </button>
                  </td>
                  <td className="mono">{a.provider ?? "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </details>
    </div>
  );
}

function TablesView({ documentId,revision,tables, current, selected, onPick, download, busy }: {
  documentId:string; revision:number; tables: ReturnType<typeof tableIndex>; current: number; selected: string|null;
  onPick: (a: Atom)=>void; download?:()=>void; busy: boolean;
}) {
  const { t } = useI18n();
  const guide=useTableGuide(documentId,revision,tables.length>0);
  const visible=tables.filter(tb=>tb.page===current);
  const pending=tables.flatMap(tb=>tb.pending);
  if (!tables.length) return <div className="empty">{t("workbench.noTables")}</div>;
  return (
    <>
      <div className="table-tools">
        <strong>{t("grid.found",{n:tables.length})}</strong>
        {download&&<button type="button" disabled={busy} onClick={download}>{t("grid.xlsx")}</button>}
        <label>{t("grid.go")}
          <select value={tables.find(tb=>tb.table.atom_id===selected||tb.cells.some(c=>c.atom_id===selected)||tb.unassigned.some(x=>x.line.atom_id===selected))?.sheet??""}
            onChange={e=>{const target=tables.find(tb=>tb.sheet===e.target.value);if(target)onPick(target.table);}}>
            <option value="">{t("grid.choose")}</option>
            {tables.map(tb=><option key={tb.sheet} value={tb.sheet}>
              {t("template.page",{n:tb.page+1})} · {tb.sheet} · {tb.height} × {tb.width}
            </option>)}
          </select>
        </label>
        {pending.length>0&&<button type="button" onClick={()=>{
          const next=(pending.findIndex(c=>c.atom_id===selected)+1)%pending.length;
          onPick(pending[next]!);
        }}>{t("grid.check",{n:pending.length})}</button>}
        {pending.length>0&&<small>{t("grid.note")}</small>}
      </div>
      {guide.error!=null&&<button type="button" onClick={guide.reload}>{t("grid.retryGuide")}</button>}
      {!visible.length&&<p className="meta">{t("workbench.noTables")}</p>}
      {visible.map(item => {
        const {table:tb,sheet,cells,height:rows,width,read,empty,pending:issues}=item;
        const at = (a: Atom, k: string): number => Number(a.attributes?.[k] ?? 0);
        const grid=placeCells(cells,rows,width);
        const active=cells.find(c=>c.atom_id===selected);
        if(!grid)return <div className="banner warn" key={tb.atom_id}>{sheet} · {t("grid.unsafe")}
          <button onClick={()=>onPick(tb)}>{t("grid.original")}</button>
        </div>;
        return (
          <div key={tb.atom_id} className="table-grid">
          <header><b>{sheet} · {rows} × {width}</b>
          <span>{t("grid.cells",{read,empty,issues:issues.length})}</span></header>
          {!guide.loading&&!guide.error&&guide.data&&<TableGuide guide={guide.data} tables={tables} grid={item} onPick={onPick}/>}
          {item.reported>0&&<details className="unassigned-lines" open={item.unassigned.some(x=>x.line.atom_id===selected||x.touched.some(c=>c.atom_id===selected))||undefined}>
            <summary>{t("grid.crossing",{n:item.reported})}</summary>
            <p>{t("grid.crossingHint")}</p>
            {item.incomplete&&<p className="banner warn">{t("grid.crossingPartial")}</p>}
            {item.unassigned.map(({line,touched},i)=><div key={line.atom_id} className="crossing-row">
              <button type="button" aria-pressed={selected===line.atom_id} onClick={()=>onPick(line)}>
                <strong>{t("grid.crossingLine",{n:i+1})}</strong> <bdi>{line.text}</bdi>
              </button>
              <div>{touched.map(c=><button type="button" key={c.atom_id}
                className="link" aria-current={c.atom_id===selected} onClick={()=>onPick(c)}>
                {t("grid.position",{r:at(c,"row")+1,c:at(c,"col")+1})}
              </button>)}</div>
            </div>)}
          </details>}
          {active && <div className="grid-context">
            <strong>{t("grid.position",{r:at(active,"row")+1,c:at(active,"col")+1})}</strong>
            <div>{Array.from(new Set(grid[at(active,"row")]!)).map(c=>c&&<button type="button" key={c.atom_id}
              aria-pressed={selected===c.atom_id} onClick={()=>onPick(c)}>
              {t("grid.column",{n:at(c,"col")+1})} · {cellStatus(c)==="text"?c.text:cellStatus(c)==="empty"?t("workbench.cellEmpty"):cellStatus(c)==="conflict"?t("workbench.cellConflict"):t("workbench.cellUnread")}
            </button>)}</div>
          </div>}
          <div className="table-scroll">
          <table className="data grid" data-table={tb.atom_id} aria-label={t("workbench.tables")}>
            <tbody>
              {Array.from({ length: rows }, (_, r) => (
                <tr key={r}>
                  {displayRow(grid[r]!,r)
                    .map(({cell:c,col}) => {
                      if(!c)return <td key={"gap-"+col} data-content="missing"><span className="meta">{t("grid.gap")}</span></td>;
                      const content = cellStatus(c);
                      return (
                        <td
                          key={c.atom_id}
                          rowSpan={Math.max(1, at(c, "row_span"))}
                          colSpan={Math.max(1, at(c, "col_span"))}
                          data-content={content}
                        >
                          <button type="button" className="link" aria-pressed={selected === c.atom_id} onClick={() => onPick(c)}>
                            {content === "text" ? (
                              c.text
                            ) : content === "empty" ? (
                              <span className="meta">{t("workbench.cellEmpty")}</span>
                            ) : content === "conflict" ? (
                              <span className="status err">{t("workbench.cellConflict")}</span>
                            ) : (
                              <span className="status warn">{t("workbench.cellUnread")}</span>
                            )}
                          </button>
                        </td>
                      );
                    })}
                </tr>
              ))}
            </tbody>
          </table></div></div>
        );
      })}
    </>
  );
}

function ReadingComparison({comparison,revision,inspect}: {
  comparison: RevisionCompare;
  revision: number;
  inspect: (path: string) => void;
}) {
  const {t}=useI18n();
  const rows=comparison.readings;
  if(!rows) return null;
  const reviews = rows.field_review ?? [];
  const dual = reviews.filter(r=>r.status==="dual").length;
  const current = comparison.base.revision === revision ? "base" : "other";
  const labels:Record<string,string>={E09:"Tesseract",PDF_TEXT:t("revOCR.pdf")};
  return <section className="reading-comparison" aria-label={t("revOCR.title")}>
    <strong>{t("revOCR.title")}</strong>
    {(["base","other"] as const).map(side=><div key={side} className="revision-readers">
      <span>{t("workbench.revision",{n:comparison[side].revision})}</span>
      <div>{rows[side].map(({id,version})=><code key={id+"-"+version} title={version??id}>
        {labels[id]??(id==="E04"&&version?.includes("PP-OCR")?"PP-OCRv5 Mobile":
          id==="E01"&&version?.includes("/basic-onnx/")?"MinerU "+version.split("/")[0]:id)}
      </code>)}{!rows[side].length && t("revOCR.none")}</div>
    </div>)}
    <dl>{(["same","different","only_base","only_other","empty"] as const).map(k=>
      <div key={k} data-alert={!!rows.counts[k]&&k!=="same"}>
        <dt>{t(`revOCR.${k}`,{a:comparison.base.revision,b:comparison.other.revision})}</dt>
        <dd>{rows.counts[k]}</dd>
      </div>)}</dl>
    {!!rows.unresolved?.length && <details className="field-review pending-review" open>
      <summary>{t("fieldReview.pending",{n:rows.unresolved.length})}</summary>
      <ul>{rows.unresolved.map(r=><li key={r[current]}>
        <button type="button" className="link" title={t("record.locate")} onClick={()=>inspect(r[current])}>
          {r[current]}
        </button>
        <span>{t(`fieldReview.${r.reason}`)}</span>
      </li>)}</ul>
    </details>}
    {reviews.length > 0 && <details className="field-review matching-review">
      <summary>{t("fieldReview.summary",{dual,total:reviews.length})}</summary>
      <ul>{reviews.map(r=><li key={r[current]}>
        <button type="button" className="link" title={t("record.locate")} onClick={()=>inspect(r[current])}>
          {r[current]}
        </button>
        <span>{t(`fieldReview.${r.status}`)}</span>
      </li>)}</ul>
    </details>}
    <small>{t("revOCR.hint")}</small>
  </section>;
}

function Crosscheck({comparison,revision,jump,comparisonJob}:{comparisonJob?:string|null;comparison:RevisionCompare;revision:number;jump:(page:number,id:string)=>void}){
  const {t}=useI18n();
  const data=comparison.readings?.crosscheck;
  const [limit,setLimit]=useState(10);
  if(!data)return null;
  const side=comparison.base.revision===revision?"base":"other";
  return <section className="ocr-cross" aria-label={t("cross.title")}>
    <strong>{t("cross.title")}</strong>
    <p className="meta">{t(data.status==="source_mismatch"?"cross.mismatch":"cross.hint")}</p>
    <div className="toolbar">{(["digits","different","spacing","same","same_engine","unverified","missing"] as const).map(k=>
      data.counts[k]?<span key={k}>{t(`cross.${k}`)} · {data.counts[k]}</span>:null)}</div>
    {data.pages.slice(0,limit).map(row=><details key={row.page_index}>
      <summary>{t("lookup.page",{n:row.page_index+1})} · {t(`cross.${row.status}`)}
        {row.cny_review && <> · {t("moneyReview.title",{n:row.cny_review.rows.length})}</>}
        {!!row.region_gaps?.length && <> · {t("report.regionGaps",{n:row.region_gaps.length})}{row.region_limited?"+":""}</>}
        {!!row.number_diffs?.length && <> · {t("cross.numberCount",{n:row.number_diffs.length})}{row.number_limited?"+":""}</>}
        {!!row.table_review?.changed && <> · {t("cross.cellChanges",{n:row.table_review.changed})}</>}
        {!!row.table_review?.context_count && <> · {t("cross.contextCount",{n:row.table_review.context_count})}</>}
        {!!row.table_review?.unpaired && <> · {t("cross.unpaired",{n:row.table_review.unpaired})}</>}
      </summary>
      {row.source_issue && <p className="banner warn">{t(`cross.${row.source_issue}`)}</p>}
      {(["base","other"] as const).map((s,i)=><div key={s}>
        <small>{t("workbench.revision",{n:comparison[s].revision})} · {row.engines[i]?.join(" + ")||"—"}</small>
        {row.issues?.[s]?.map(issue=><div className="banner warn cross-issue" key={issue.kind}>
          <span>{t(`cross.${issue.kind}`,{n:issue.count})}</span>
          {side===s && issue.atom_id && <button type="button" onClick={()=>jump(row.page_index,issue.atom_id!)}>
            {t("cross.issueLocate")}
          </button>}
        </div>)}
        {!row.issues?.[s]?.length && <p>{row[s]?.excerpt||"—"}</p>}
      </div>)}
      {!row.issues?.[side]?.length && row[side] && <button type="button" onClick={()=>jump(row.page_index,row[side]!.atom_id)}>{t("cross.locate")}</button>}
      {row.region_limited && <p className="banner warn">{t("cross.regionLimit")}</p>}
      {!!row.region_gaps?.length && <section className="region-review">
        <h4>{t("report.regions")}</h4>
        <p className="meta">{t("cross.regionHint")}</p>
        <ol className="ocr-numbers">{row.region_gaps.map((gap,index)=>{
          const rev=comparison[gap.side].revision;
          const label=t("cross.regionLocate",{n:index+1});
          return <li key={gap.side+":"+gap.atom_id}>
            <small>{t("workbench.revision",{n:rev})} · {row.engines[gap.side==="base"?0:1].join(" + ")}</small>
            <p>{gap.excerpt}{gap.clipped?"…":""}</p>
            {gap.side===side?<button type="button" onClick={()=>jump(row.page_index,gap.atom_id)}>{label}</button>:
              comparisonJob?<a href={href({name:"workbench",jobId:comparisonJob,source:{revision:rev,page:row.page_index,atom:gap.atom_id}})}>{label} ↗</a>:
              <small>{t("cross.regionUnavailable")}</small>}
          </li>;
        })}</ol>
      </section>}
      {row.cny_review && <section className="money-review">
        <h4>{t("moneyReview.title",{n:row.cny_review.rows.length})}</h4>
        <p className="meta">{t("moneyReview.hint")}</p>
        <ol className="ocr-numbers">{row.cny_review.rows.map((item,index)=>{
          const current = item[side];
          return <li key={index}>
            <strong>{t(`moneyReview.${item.cue}`)} · {t(`moneyReview.${item.status}`)}</strong>
            {(["base","other"] as const).map((s,i)=>{
              const hit = item[s];
              return hit && <p key={s}>
                <small>{row.engines[i]?.join(" + ")} · {t("workbench.revision",{n:comparison[s].revision})} · {t(`moneyReview.${hit.check}`)}</small>
                {hit.context}<mark>{hit.quote}</mark>
              </p>;
            })}
            {current && <button type="button" onClick={()=>jump(row.page_index,current.atom_id)}>
              {t("moneyReview.locate",{n:index+1})}
            </button>}
          </li>;
        })}</ol>
        {row.cny_review.limited && <p className="meta">{t("moneyReview.limit")}</p>}
      </section>}
      {row.table_review&&<section className="ocr-cells">
        <h4>{t("cross.cellSummary",{same:row.table_review.matched,diff:row.table_review.changed,unknown:row.table_review.unverified})}</h4>
        {!!row.table_review.unpaired&&<p className="banner warn">{t("cross.cellSkip",{n:row.table_review.unpaired})}</p>}
        <CellContext engines={row.engines} review={row.table_review} comparison={comparison} side={side} locate={id=>jump(row.page_index,id)}/>
        {row.table_review.diffs.length>0&&<>
          <p className="meta">{t("cross.cellHint")}</p>
          <ol className="ocr-numbers">{row.table_review.diffs.map((d,index)=><li key={index}>
            <strong>{t("grid.position",{r:d.row+1,c:d.col+1})}
              {(d.row_span>1||d.col_span>1)&&<> · {d.row_span} × {d.col_span}</>}
            </strong>
            {(["base","other"] as const).map((s,i)=><p key={s}>
              <small>{row.engines[i]?.join(" + ")} · {t("workbench.revision",{n:comparison[s].revision})} · {d[s].table_id}</small>
              <mark>{d[s].start?"…":""}{d[s].text}{(d[s].trailing??d[s].clipped)?"…":""}</mark>
            </p>)}
            <button type="button" onClick={()=>jump(row.page_index,d[side].atom_id)}>
              {t("cross.locateCell",{n:index+1})}
            </button>
          </li>)}</ol>
          {row.table_review.changed>row.table_review.diffs.length&&<p className="meta">{t("cross.cellLimit",{n:row.table_review.diffs.length})}</p>}
        </>}
      </section>}
      {!!row.number_diffs?.length && <>
        <p className="meta">{t("cross.numberHint")}</p>
        <ol className="ocr-numbers">
          {row.number_diffs.map((diff,index)=>{
            const current=diff[side];
            return <li key={index}>
              {diff.alignment && <small>{t(`cross.align_${diff.alignment}`)}</small>}
              {diff.symbols?.map(reason=><strong className="review-warn" key={reason}> · {t(`cross.symbol_${reason}`)}</strong>)}
              {(["base","other"] as const).map((s,i)=>{
                const hit=diff[s];
                return <p key={s}>
                  <small>{row.engines[i]?.join(" + ")} · {t("workbench.revision",{n:comparison[s].revision})}</small>
                  {hit?.stamp_context && <small className="review-warn">{t("cross.stampContext")}</small>}
                  {hit?<span>{hit.before}<mark>{hit.number}{hit.clipped?"…":""}</mark>{hit.after}</span>
                    :<em>{t("cross.noNumber")}</em>}
                </p>;
              })}
              {current && <button type="button" onClick={()=>jump(row.page_index,current.atom_id)}>
                {t("cross.jumpNumber",{n:index+1})}
              </button>}
            </li>;
          })}
        </ol>
      </>}
      {row.number_limited && <p className="meta">{t("cross.numberLimit")}</p>}
    </details>)}
    {limit<data.pages.length && <button onClick={()=>setLimit(limit+10)}>{t("cross.more")}</button>}
    {data.omitted>0 && <p>{t("cross.omitted",{n:data.omitted})}</p>}
  </section>;
}

function Revisions({ documentId, revision, inspect, jump, initialCompare }: { initialCompare?:number; jump:(page:number,id:string)=>void; documentId: string; revision: number; inspect:(path:string)=>void }) {
  const { t } = useI18n();
  const info = useAsync(
    (s) => get<{ revisions: { revision: number; job_id?:string|null }[] }>(`/api/v1/documents/${documentId}/inspect`, s).then((r) => r.data.revisions),
    [documentId],
  );
  const others = (info.data ?? []).map((r) => r.revision).filter((r) => r !== revision);
  const [other, setOther] = useState<number | null>(null);
  const target = other ?? (initialCompare ? (others.includes(initialCompare) ? initialCompare : null) : others.at(-1) ?? null);
  const comparisonJob=info.data?.find(r=>r.revision===target)?.job_id;
  if (info.error) return <ErrorBanner error={info.error} onRetry={info.reload} />;
  if (!info.data) return <Loading />;
  if (initialCompare && target===null) return <p className="banner warn">{t("multi.noRevision")}</p>;
  if (others.length === 0) return <div className="empty">{t("workbench.onlyOne")}</div>;
  return (
    <>
      <div className="revision-choice"><label>
        {t("workbench.compareWith")}{" "}
        <select value={target ?? ""} onChange={(e) => setOther(Number(e.target.value))}>
          {others.map((r) => (
            <option key={r} value={r}>
              {t("workbench.revision", { n: r })}
            </option>
          ))}
        </select>
      </label>
      {comparisonJob && <a className="comparison-job" href={href({name:"workbench",jobId:comparisonJob})}>
        {t("record.open",{n:target??"—"})} ↗</a>}</div>
      {target !== null && <RevisionResults key={target} {...{documentId, revision, target, inspect, jump, comparisonJob}} />}
    </>
  );
}

function RevisionResults({documentId, revision, target, inspect, jump, comparisonJob}: {
  comparisonJob?:string|null;
  documentId: string;
  revision: number;
  target: number;
  inspect: (path: string) => void;
  jump: (page: number, id: string) => void;
}) {
  const { t } = useI18n();
  const label = useTemplateName();
  const base = Math.min(revision, target);
  const other = Math.max(revision, target);
  const cmp = useAsync(async (signal) => {
    const { data } = await get<RevisionCompare>(
      `/api/v1/documents/${documentId}/compare${qs({base, other})}`, signal,
    );
    if (data.document_id !== documentId || data.base?.revision !== base || data.other?.revision !== other) {
      return null;
    }
    return data;
  }, [documentId, base, other]);
  if (cmp.loading) return <Loading />;
  if (cmp.error) return <ErrorBanner error={cmp.error} onRetry={cmp.reload} />;
  const result = cmp.data;
  if (!result) return <div role="alert" className="banner err"><span>{t("multi.wrongPair")}</span>{" "}<button className="link" onClick={cmp.reload}>{t("state.retry")}</button></div>;
  return (
    <>
      {result.readings && <ReadingComparison comparison={result} revision={revision} inspect={inspect}/>}
      <Crosscheck comparisonJob={comparisonJob} comparison={result} revision={revision} jump={jump}/>
      {result.records&&<div className="record-comparison">
        <p>{t("record.compare")}</p>
        {(["base","other"] as const).map(side=><div key={side}>
          <strong>{t("workbench.revision",{n:result[side].revision})}</strong>
          {result.records![side].length ? result.records![side].map((r,i)=>
            <span key={i}><code>records[{i}]</code> {r.template?label(r.template):t("split.skip")} · {r.start+1===r.end?t("template.page",{n:r.end}):t("split.span",{a:r.start+1,b:r.end})}</span>)
            : <span>{t("record.whole")}</span>}
        </div>)}
      </div>}
      {result.identical || (result.field_changes.length === 0) ? (
        <div className="empty">{t(result.identical?"workbench.identical":"record.noChanges")}</div>
      ) : null}
      {result.field_changes.length ? (
        <table className="data revision-diff" aria-label={t("workbench.revisions")}>
          <thead><tr>
            <th>{t("schema.name")}</th><th>{t("workbench.change")}</th>
            <th>{t("workbench.revision",{n:result.base.revision})}</th>
            <th>{t("workbench.revision",{n:result.other.revision})}</th>
          </tr></thead>
          <tbody>
            {result.field_changes.map(c=>{
              const isBase=result.base.revision===revision;
              const canLocate=isBase?c.change!=="added":c.change!=="removed";
              const path=isBase?c.field:c.other_field??c.field;
              const text=c.field+(c.other_field?" → "+c.other_field:"");
              return <tr key={c.change+"-"+c.field} data-change={c.change}>
                <td className="mono">{canLocate ?
                  <button className="link" type="button" title={t("record.locate")} onClick={()=>inspect(path)}>{text}</button> : text}</td>
                <td><span>{t(`record.${c.change}`)}</span></td>
                {([0,1] as const).map(i=><td key={i}>
                  {(i===0 ? c.change==="added" : c.change==="removed")
                    ? <span className="meta">{t("workbench.absent")}</span> : <Value v={c.values[i]}/>}
                  {c.disposition?.[i]&&<Status kind="disposition" value={c.disposition[i]}/>}
                </td>)}
              </tr>;
            })}
          </tbody>
        </table>
      ) : null}
    </>
  );
}

function VariantImage({ variant, zoom, onClose }: { variant: Variant; zoom: number; onClose: () => void }) {
  const { t } = useI18n();
  const [url, setUrl] = useState<string | null>(null);
  const [error, setError] = useState<unknown>(null);
  useEffect(() => {
    let live = true;
    let made: string | null = null;
    setUrl(null);
    setError(null);
    artifactUrl(variant.artifactId)
      .then((u) => {
        made = u;
        if (live) setUrl(u);
        else releaseBlob(u);
      })
      .catch((e: unknown) => live && setError(e));
    return () => {
      live = false;
      if (made) releaseBlob(made);
    };
  }, [variant.artifactId]);
  return (
    <figure className="variant" aria-label={t("workbench.variant")}>
      <figcaption>
        {t("workbench.variant")} · {t("workbench.page", { n: variant.pageIndex + 1 })}{" "}
        <button type="button" onClick={onClose}>
          {t("workbench.variantHide")}
        </button>
        {variant.transformed ? <div className="meta">{t("workbench.variantUnmapped")}</div> : null}
      </figcaption>
      {error ? <ErrorBanner error={error} /> : null}
      {url ? <img src={url} alt={t("workbench.variant")} style={{ width: `${zoom * 100}%` }} /> : error ? null : <Loading />}
    </figure>
  );
}

const stageResults: Record<string, Tab> = {
  recognize: "text", reconcile: "tables", ground: "parsed", extract: "fields",
  verify: "reviews", repair: "fields", finalize: "revisions",
};

function Timeline({ currentPage, locateField, readingRows, reviewBand, reviewDate, result, refresh, locate, locateReading, onPage, jobId, live, ready, onResult, focusNode, sources, onRepairLocation }: {
  readingRows:ReturnType<typeof lineReadings>;
  reviewBand?:(path:"amount"|"sign_date",page:number)=>void;
  locateField?:(path:string)=>void;
  result?:JobResult; refresh:()=>void; locate:(value:Locate)=>void;
  reviewDate?:()=>void; locateReading:(atom:string|null,c:Reading)=>void;
  onPage: (page: number, gaps?:boolean) => void; sources: Set<number>; onRepairLocation: (loc: RepairLocation) => void;
  jobId: string; live: JobDetail; ready: boolean; onResult: (tab: Tab) => void; focusNode: import("../router").StepFocus | null; currentPage:number;
}) {
  const { t, dateTime } = useI18n();
  const { can } = useSession();
  const [receipts, setReceipts] = useState<string | null>(null);
  const trace = useAsync((s) => get<Trace>(`/api/v1/jobs/${jobId}/trace`, s).then((r) => r.data), [jobId, live]);
  // Heartbeats extend leases without publishing a new job event. Read once per observed deadline.
  const nextExpiry=live.status==="running" ? Math.min(...(trace.data?.nodes??[]).flatMap(n=>{
    const iso=n.lease_expires_at;
    if(n.status!=="running" || !iso) return [];
    const deadline=Date.parse(/[zZ]|[+-]\d\d:\d\d$/.test(iso) ? iso : iso+"Z");
    return Number.isFinite(deadline)?[deadline]:[];
  })) : Infinity;
  useEffect(()=>{
    if(!Number.isFinite(nextExpiry) || trace.error) return;
    const timer=window.setTimeout(trace.reload,Math.max(2000,nextExpiry-Date.now()+250));
    return ()=>window.clearTimeout(timer);
  },[nextExpiry,trace.reload,trace.error]);
  const [compare,setCompare]=useState(false);
  const [readingFocus,setReadingFocus]=useState<{page:number;kind:ComparisonKind;serial:number}>();
  const counts=useMemo(()=>pageCounts(readingRows),[readingRows]);
  const doc=result?.document;
  const allowed=can("reviews:read") && can("evidence:read") && can("evidence:sensitive");
  const routes=useMemo(()=>allowed && result ? sourceRoutes(result,jobId) : null,[allowed,result,jobId]);
  const [focus,setFocus]=useState<SourceTarget>();
  const opener=useRef<HTMLElement | null>(null);
  const reviewSource=(target:SourceTarget)=>{
    opener.current=document.activeElement instanceof HTMLElement ? document.activeElement : null;
    onPage(target.page);
    setFocus(target);
  };
  const focused=focus && routes && focus.document===result?.document_id && focus.revision===result.revision &&
    (focus.atom ? routes.lines.get(focus.atom)?.anchor===focus.anchor : routes.pages.has(focus.page)) ? focus : null;
  const back=()=>{
    setFocus(undefined);
    window.requestAnimationFrame(()=>{
      opener.current?.focus({preventScroll:true});
      opener.current?.scrollIntoView({block:"center"});
    });
  };
  const [openRepair, setOpenRepair] = useState<number | null>(null);
  const listRef = useRef<HTMLOListElement>(null);
  const hasTrace = !!trace.data;
  useEffect(() => {
    if (!hasTrace || !focusNode || focusNode.check) return;
    const details = listRef.current?.querySelector<HTMLDetailsElement>(`details[data-node="${CSS.escape(focusNode.id)}"][data-attempt="${focusNode.attempt}"]`);
    if (details) {
      details.open = true;
      details.querySelector("summary")?.focus();
    }
  }, [focusNode, hasTrace]);
  if (trace.error) return <ErrorBanner error={trace.error} onRetry={trace.reload} />;
  if (!trace.data) return <Loading />;
  const tr = trace.data;
  const latest = latestSteps(tr);
  const leased=live.status==="running" ? Array.from(latest.values()).filter(node=>
    node.status==="running" && node.lease_expires_at && Number.isFinite(Date.parse(node.lease_expires_at))) : [];
  const stopped=tr.job.stop_detail;
  const matching=stopped ? tr.nodes.filter(n=>n.status==="failed" && n.stage===stopped.stage
    && n.attempt===stopped.attempt && n.error_code===tr.job.error_code && n.assignment?.required!==false) : [];
  const failedStep=matching.length===1 ? matching[0] : undefined;
  const children = new Map<string, string[]>();
  const prerequisites=(step:TraceNode)=>{
    const deps=step.depends_on??[];
    return step.stage==="reconcile" ? [...new Set([...deps,...Array.from(latest.values())
      .filter(n=>n.assignment?.successor_of==="recognize").map(n=>n.node_id)])] : deps;
  };
  for (const step of latest.values()) {
    for (const parent of prerequisites(step)) {
      const group = children.get(parent) ?? [];
      group.push(step.node_id);
      children.set(parent, group);
    }
  }
  const openStep = (node: TraceNode) => {
    const detail = listRef.current?.querySelector<HTMLDetailsElement>(`details[data-node="${CSS.escape(node.node_id)}"][data-attempt="${node.attempt}"]`);
    if (!detail) return;
    detail.open = true;
    detail.querySelector("summary")?.focus({preventScroll:true});
    detail.scrollIntoView({block:"start"});
  };
  const stepLinks = (ids: string[] | undefined, label: string) => ids?.length ? <>
    <dt>{label}</dt>
    <dd className="step-links">{ids.map(id => {
      const target = latest.get(id);
      if (!target) return <code key={id}>{id}</code>;
      const role = `ade.${target.stage}`;
      return <button type="button" className="link" key={id} onClick={() => openStep(target)}
        title={target.node_id}>{target.retry?t("retry.title"):hasKey(role) ? t(role) : id} · {t("workbench.attempt")} {target.attempt}</button>;
    })}</dd>
  </> : null;
  return (
    <>
      {focused && <SourceReview target={focused} back={back} locate={locate} refresh={refresh}/>}
      <div hidden={!!focused} className="timeline-details">
      <StopGuidance job={tr.job} inspect={failedStep ? ()=>openStep(failedStep) : undefined}/>
      {leased.length>0 && <section className="active-lease" aria-label={t("lease.title")}>
        <header><h4>{t("lease.title")}</h4>
          <button className="link" type="button" disabled={trace.loading} onClick={trace.reload}>{t("lease.refresh")}</button>
        </header>
        {leased.map(node=>{
          const role="ade."+node.stage;
          return <button key={node.node_id} type="button" onClick={()=>openStep(node)}>
            <span>{hasKey(role) ? t(role) : node.node_id} · {t("takeover.attempt",{n:node.attempt})}</span>
            <time dateTime={node.lease_expires_at}>{dateTime(node.lease_expires_at!)}</time>
          </button>;
        })}
        <small>{t("lease.note")}</small>
      </section>}
      <AgentFlow trace={tr} currentPage={currentPage} checkFocus={focusNode?.check ? focusNode : undefined} batchId={live.batch_id}
        reviewable={routes ? new Set(routes.pages.keys()) : undefined}
        reviewPage={routes ? index=>{const page=routes.pages.get(index); if(page)reviewSource(page);} : undefined}
        locateField={ready ? locateField : undefined} sources={sources} onPage={onPage} counts={counts}
        inspect={(page,kind)=>{
          const stage=latest.get("reconcile");
          if(!stage) return;
          if(sources.has(page)) onPage(page);
          setReadingFocus(prev=>({page,kind,serial:(prev?.serial??0)+1}));
          setCompare(true);
          openStep(stage);
        }}
        review={ready && can("reviews:read") ? () => go({name:"workbench", jobId, tab:"conflicts"}) : undefined}
        reviewBand={ready && can("reviews:read") && can("evidence:read") ? reviewBand : undefined}
        reviewDate={ready && can("reviews:read") ? reviewDate : undefined}
        reviewPrice={ready && can("reviews:read") ? () => go({name:"workbench", jobId, tab:"amounts"}) : undefined}
        open={openStep}/>
      <h3>{t("workbench.plan")}</h3>
      <ul>
        {tr.plans.map((p) => (
          <li key={p.revision} className="mono">
            r{p.revision} · {p.pattern} · {p.nodes} {p.reason_code ? `· ${p.reason_code}` : ""}
          </li>
        ))}
      </ul>
      {can("trace:read") && <TraceVerification key={jobId} jobId={jobId}/>}
      <ol ref={listRef} className="process-stages" aria-label={t("workbench.timeline")}>
        {tr.nodes.map((node) => {
          const stage = node.stage ?? node.node_id;
          const title = `flow.${stage}`;
          const description = `${title}.help`;
          const view = stageResults[stage];
          return <li key={`${node.node_id}-${node.attempt}`}>
            <details data-node={node.node_id} data-attempt={node.attempt} onToggle={e => {
              if (node===latest.get("reconcile")) setCompare(e.currentTarget.open);
              if (node.node_id === "repair") {
                const open = e.currentTarget.open;
                setOpenRepair(current => open ? node.attempt : current === node.attempt ? null : current);
              }
            }}>
              <summary><strong>{node.retry?t("retry.title"):hasKey(title) ? t(title) : node.node_id}</strong><Status value={node.status} /></summary>
              {node.retry?<RetrySummary node={node} onPage={onPage} sources={sources}/>:hasKey(description) && <p>{t(description)}</p>}
              {node===latest.get("recognize") && <FirstReadPages initialIssue={focusNode?.id===node.node_id && focusNode.attempt===node.attempt ? focusNode.issue : undefined} node={node} sources={sources} onPage={onPage}/>}
              {compare && doc && node===latest.get("reconcile") && node.page_outcomes?.length ?
                <LineReadings key={readingFocus?.serial} rows={readingRows} focus={readingFocus} doc={doc}
                  lines={routes?.lines} review={routes ? reviewSource : undefined} locate={locateReading}/> : null}
              <dl>
                {node.assignment && <>
                  <dt>{t("ade.role")}</dt><dd><code>{node.assignment.agent}</code> · r{node.assignment.plan_revision}
                    {node.assignment.commit_owner && <> · {t("ade.owner")}</>}</dd>
                  <dt>{t("ade.output")}</dt><dd>{node.assignment.output_port} · {t(node.assignment.required ? "ade.required" : "ade.optional")}</dd>
                  <dt>{t("ade.limit")}</dt><dd>{node.assignment.budget_units}</dd>
                  {node.assignment.successor_of && <><dt>{t("ade.retry")}</dt><dd>{node.assignment.successor_of==="recognize"?t("ade.recognize"):node.assignment.successor_of}</dd></>}
                </>}
                <dt>{t("workbench.stage")}</dt><dd className="mono">{node.node_id}</dd>
                {stepLinks(prerequisites(node), t("flow.dependencies"))}
                {latest.get(node.node_id) === node && stepLinks(children.get(node.node_id), t("flow.downstream"))}
                <dt>{t("workbench.attempt")}</dt><dd>{node.attempt}</dd>
                <dt>{t("workbench.queued")}</dt><dd>{node.queued_ms === null ? "—" : `${node.queued_ms} ms`}</dd>
                <dt>{t("workbench.duration")}</dt><dd>{node.run_ms === null ? "—" : `${node.run_ms} ms`}</dd>
              </dl>
              {node.node_id === "repair" && openRepair === node.attempt && ["succeeded", "partial"].includes(node.status) &&
                <RepairHistory jobId={jobId} attempt={node.attempt} sources={sources} onLocate={onRepairLocation}/>}
              {can("trace:read") && <div className="stage-receipts">
                <button type="button" aria-expanded={receipts === `${node.node_id}:${node.attempt}`}
                  onClick={() => setReceipts(current => current === `${node.node_id}:${node.attempt}` ? null : `${node.node_id}:${node.attempt}`)}>
                  {t("stageReceipts.title")}
                </button>
                {receipts === `${node.node_id}:${node.attempt}` &&
                  <StageReceipts key={jobId} jobId={jobId} node={node}/>}
              </div>}
              {node.error_code && <p className="mono">{node.error_code}</p>}
              {ready && view && <button type="button" onClick={() => onResult(view)}>{t("flow.open", { view: t(`workbench.${view}`) })}</button>}
            </details>
          </li>;
        })}
      </ol>
      <h3 style={{ marginTop: 8 }}>{t("workbench.events")}</h3>
      <ol className="meta">
        {tr.events.slice(-50).map((e) => (
          <li key={e.seq}>
            <span className="num">{dateTime(e.at)}</span> <span className="mono">{e.kind}</span>
          </li>
        ))}
      </ol>
      </div>
    </>
  );
}

type FieldReview = {path:string; revision:number; regionPage?:number; fromTimeline?:boolean};

function JobReviews({ fields, initialReview, fieldReview, exitFilter, backToField, jobId, batchId, initialAmounts, initialPending, initialConflicts, onLocate, onDone }: { fields:Field[]; initialReview?:string; fieldReview?:FieldReview; exitFilter:()=>void; backToField:()=>void; jobId: string; batchId?:string|null; initialAmounts:boolean; initialPending: boolean; initialConflicts: boolean; onLocate: (l: Locate) => void; onDone: () => void }) {
  const { t } = useI18n();
  const [pending, setPending] = useState(initialPending);
  const [conflictsOnly, setConflictsOnly] = useState(initialConflicts);
  const [amountsOnly, setAmountsOnly] = useState(initialAmounts);
  const [sequence, setSequence] = useState(0);
  const [selectedField,setSelectedField] = useState("");
  const selectReviewField = (name: string) => {
    setOpen(null);
    setSelectedField(name);
    setConflictsOnly(false);
    setAmountsOnly(false);
  };
  const rows = useReviewPage(pending ? "pending" : "all", jobId, conflictsOnly, amountsOnly, fieldReview, initialReview, selectedField);
  const [open, setOpen] = useState<string | null>(null);
  useEffect(() => {
    if (rows.data?.length === 1 && !open && (amountsOnly || selectedField || fieldReview || (initialReview && initialReview === rows.data[0]?.id))) setOpen(rows.data[0]!.id);
  }, [amountsOnly, selectedField, fieldReview, initialReview, rows.data, open]);
  if (rows.error) return <ErrorBanner error={rows.error} onRetry={rows.reload} />;
  if (!rows.data) return <Loading />;

  return (
    <>
      {initialReview ? <div className="review-scope">
        <div><strong>{t("review.linked")}</strong>
          <a href={href({name:"workbench",jobId,tab:"reviews"})}>{t("workbench.clearField")}</a>
        </div>
      </div> : fieldReview ? <div className="review-scope">
        <div><strong>{fieldReview.path}</strong><span>{t("workbench.reviewRevision",{n:fieldReview.revision})}</span></div>
        <div><button type="button" onClick={backToField}>{t(fieldReview.regionPage!==undefined || fieldReview.fromTimeline?"ade.backToFlow":"workbench.returnField")}</button>
        <button className="link" type="button" onClick={exitFilter}>{t("workbench.clearField")}</button></div>
      </div> : <>
      {!!fields.length && <label>{t("review.byField")} <select value={selectedField}
        onChange={e=>selectReviewField(e.target.value)}>
        <option value="">{t("review.allFields")}</option>
        {fields.map(f=><option key={f.name} value={f.name}>{fieldLabel(f) ? fieldLabel(f)+" · " : ""}{f.name}</option>)}
      </select></label>}
      <label><input type="checkbox" checked={pending} onChange={e => { setOpen(null); setPending(e.target.checked); }}/> {t("review.onlyPending")}</label>
      <label><input type="checkbox" checked={conflictsOnly} onChange={e => { setOpen(null); setSelectedField(""); setConflictsOnly(e.target.checked); setAmountsOnly(false); }}/> {t("ade.onlyConflicts")}</label>
      <label><input type="checkbox" checked={amountsOnly} onChange={e=>{setOpen(null);setSelectedField("");setAmountsOnly(e.target.checked);setConflictsOnly(false);}}/> {t("amounts.only")}</label>
      {amountsOnly && fields.filter(f =>
        (f.name === "amount" || f.name === "total") &&
        (f.disposition === "missing" || (f.disposition === "unsupported" && !f.evidence.length)) &&
        !f.reasons.includes("REDACTED_BY_ACL")
      ).map(f => <div key={f.path} className="banner info">
        <p>{t("amounts.missing")}</p>
        <button type="button" onClick={() => {setPending(false); selectReviewField(f.name);}}>
          {t("amounts.inspectMissing")} · {fieldLabel(f) || f.name}
        </button>
      </div>)}
      </>}
      {(amountsOnly || (fieldReview?.path==="amount" && fieldReview.regionPage!==undefined)) && batchId && <AmountQueue jobId={jobId} batchId={batchId} sequence={sequence}/>}
      <ReviewPagination page={rows}/>
      {!open && !rows.data.length && <div className="empty">{t(fieldReview||initialReview?"workbench.noReviewItem":"state.empty")}</div>}
      <table className="data">
        <tbody>
          {rows.data.map((r) => (
            <tr key={r.id} className="clickable" aria-selected={open === r.id} onClick={() => setOpen(r.id)}>
              <td>
                <button type="button" className="link" onClick={() => setOpen(r.id)}>
                  {r.target ? reviewTarget(r.target, t) : r.atom_id ?? r.id}
                </button>
              </td>
              <td title={r.reason_codes.join(", ")}>{r.reason_codes.map(code => reviewReason(code, t)).join(" · ")}</td>
              <td>
                <Status value={r.status} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {open ? (
        <ReviewPanel
          key={open}
          itemId={open} onRefresh={rows.reload} initialRegion={fieldReview?.regionPage}
          onLocate={onLocate}
          onDone={() => {
            rows.reload();
            setSequence(n=>n+1);
            onDone();
          }}
        />
      ) : null}
    </>
  );
}

type TextLayerReport = {preserved?:number;pages_without_coverage?:number[];placed:number;skipped_without_bbox:number;region_segments?:number;pages_without_added_text?:number[]};

export default function Workbench({ jobId, initialReview, initialCompare, initialTab, initialFocus, initialField, initialSource }: { jobId: string; initialReview?:string; initialSource?: import("../router").SourceFocus; initialField?: import("../router").FieldFocus; initialFocus?: import("../router").StepFocus; initialCompare?: number; initialTab?: "reviews" | "timeline" | "conflicts" | "amounts" | "revisions" }) {
  const { t, number } = useI18n();
  const { can } = useSession();
  const stream = useJobStream(jobId);
  const job = stream.job;
  const [focusNode, setFocusNode] = useState<import("../router").StepFocus | null>(initialFocus ?? null);
  const [tab, setTab] = useState<Tab>(initialTab==="revisions"?"revisions":initialTab === "timeline" ? "timeline" :
    initialTab && can("reviews:read") ? "reviews" : "fields");
  const [record,setRecord]=useState<number|null>(null);
  const [fieldReview,setFieldReview]=useState<FieldReview>();
  const [fieldQuery, setFieldQuery] = useState("");
  const [fieldScope, setFieldScope] = useState("all");
  const [pane, setPane] = useState<Pane>(initialTab === "timeline" ? "process" : initialTab ? "fields" : "source");
  const [pageIndex, setPageIndex] = useState(0);
  const [zoom, setZoom] = useState(1);
  const [turns,setTurns]=useState<PreviewTurns>({});
  const [turning,setTurning]=useState(false);
  const [repairLocation, setRepairLocation] = useState<RepairLocation | null>(null);
  const [showGaps, setShowGaps] = useState(false);
  const [lens,setLens]=useState(false);
  const [showLines, setShowLines] = useState(true);
  const [sel, setSel] = useState<Selection>({ field: null, atom: null });
  const [gone, setGone] = useState(false);
  const [sideW, setSideW] = useState(400);
  const [pagesOpen, setPagesOpen] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const [format, setFormat] = useState<ExportFormat>("json");
  const [exporting, setExporting] = useState(false);
  const [exported, setExported] = useState<{revision: number; filename: string; sha256: string;layer?:TextLayerReport} | null>(null);
  const pdfGaps = exported?.layer?.pages_without_coverage ?? exported?.layer?.pages_without_added_text;
  const [exportError, setExportError] = useState<unknown>(null);
  const [variant, setVariant] = useState<Variant | null>(null);
  const canvasRef = useRef<HTMLDivElement>(null);

  const ready = job ? ["succeeded", "partial"].includes(job.status) : false;
  const result = useAsync(
    (s) =>
      ready
        ? get<JobResultResponse>(`/api/v1/jobs/${jobId}/result?view=${can("reviews:read") ? "reviewed" : "extracted"}`, s).then(({data}): JobResult => ({
            ...data,
            fields: data.fields.map(f => ({
              ...f, path: f.path ?? f.name, schema_path: f.schema_path ?? null,
              unit: f.unit ?? null, role: f.role ?? null, provenance: f.provenance ?? null,
              sources: f.sources ?? [], alternatives: f.alternatives ?? [],
            })),
          }))
        : Promise.resolve<JobResult | null>(null),
    [jobId, ready, job?.result_revision, refresh],
  );
  const res = result.data;
  const readingRows=useMemo(()=>res ? lineReadings(res.document) : [],[res]);

  // Selection identity is (document, revision, field path); a new revision keeps it only if it still exists.
  const lastRevision = useRef<number | null>(null);
  useEffect(() => {
    if (!res) return;
    if (lastRevision.current !== null && lastRevision.current !== res.revision) {
      const next=res.fields.find(f=>f.path===sel.field);
      const ev=next?.evidence[0];
      setSel({field:next?.path??null,atom:ev?.atom_id??null,span:ev?.text_span});
      setGone(!!sel.field && !next);
      setFieldReview(undefined);
      setVariant(null);
      setRepairLocation(null);
      if(ev)setPageIndex(ev.page_index);
    }
    lastRevision.current = res.revision;
  }, [res, sel.field]);

  const pages = res?.document.pages ?? [];
  const page = pages.find((p) => p.page_index === pageIndex) ?? pages[0] ?? null;
  const tables = useMemo(()=>tableIndex(res?.document.pages??[],res?.table_crossings),[res?.document.pages,res?.table_crossings]);
  const rotation = page ? turns[page.page_index] ?? 0 : 0;
  const turnPage = () => {
    if (!page || turning) return;
    setTurns(previous => {
      const index=page.page_index;
      const angle=(((previous[index]??0)+90)%360) as Rotation;
      const next={...previous};
      if (angle) next[index]=angle;
      else delete next[index];
      return next;
    });
  };
  const pageCoverage = page && res?.verification.coverage?.[page.page_index];
  const atomIndex = useMemo(() => {
    const m = new Map<string, Atom>();
    for (const p of pages) for (const a of p.atoms) m.set(a.atom_id, a);
    return m;
  }, [pages]);
  const lineOf = useCallback(
    (id: string): string => {
      let a = atomIndex.get(id);
      for (let i = 0; a && a.kind !== "line" && a.parent_id && i < 4; i++) a = atomIndex.get(a.parent_id);
      return a?.atom_id ?? id;
    },
    [atomIndex],
  );
  const fields = res?.fields ?? [];
  const field = fields.find((f) => f.path === sel.field) ?? null;
  const fieldListRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const list = fieldListRef.current;
    const row = list?.querySelector<HTMLTableRowElement>('tr[aria-selected="true"]');
    if (!list || !row || list.scrollHeight <= list.clientHeight) return;
    const bounds = list.getBoundingClientRect();
    const selected = row.getBoundingClientRect();
    const header = list.querySelector("thead")?.getBoundingClientRect().height ?? 0;
    if (selected.top < bounds.top + header) list.scrollTop += selected.top - bounds.top - header;
    else if (selected.bottom > bounds.bottom) list.scrollTop += selected.bottom - bounds.bottom;
  }, [sel.field, tab, fieldQuery, fieldScope]);
  const query = fieldQuery.trim().toLocaleLowerCase();
  const recordPrefix = res?.split && record!==null ? `records[${record}].` : "";
  const inRecord = recordPrefix ? fields.filter(f=>f.path.startsWith(recordPrefix)) : fields;
  const critical = inRecord.filter(f=>f.critical);
  const unfilled = critical.filter(f=>!f.review && f.normalized===null &&
    ["needs_review","missing","unsupported","unreadable"].includes(f.disposition));
  const heldAmount = unfilled.find(f=>f.path==="amount" && f.unit==="CNY");
  const missingCritical = inRecord.filter(f => f.critical && (f.disposition === "missing" ||
    (f.disposition === "unsupported" && f.normalized === null && !f.evidence.length)));
  const scopedFields = fieldScope === "missing" ? missingCritical
    : fieldScope === "attention" ? inRecord.filter(f => NEEDS_ATTENTION.has(f.disposition)) : inRecord;
  const visibleFields = scopedFields.filter(f => !query || [f.name, f.path, fieldLabel(f), f.raw, f.normalized]
    .some(value => value?.toLocaleLowerCase().includes(query)));

  const highlights: Highlight[] = useMemo(() => {
    if (!page) return [];
    if (sel.located) {
      const hit = sel.located;
      return hit.pageIndex === page.page_index && hit.polygon ? [{ atomId: hit.atomId, polygon: hit.polygon, transcript:hit.transcript, showSurroundings:hit.showSurroundings }] : [];
    }
    if (field)
      return field.evidence
        .filter((e) => e.page_index === page.page_index && e.polygon)
        .map((e) => ({ atomId: e.atom_id, polygon: e.polygon ?? [] }));
    const a = sel.atom ? atomIndex.get(sel.atom) : undefined;
    return a && a.polygon && a.page_index === page.page_index ? [{ atomId: a.atom_id, polygon: a.polygon }] : [];
  }, [field, page, sel.atom, sel.located, atomIndex]);

  // A cross-page jump re-renders the canvas; keep keyboard users where they were, or land on the canvas.
  const restoreFocus = (back: HTMLElement | null) =>
    window.requestAnimationFrame(() => {
      if (document.activeElement && document.activeElement !== document.body) return;
      if (back?.isConnected && back.offsetParent !== null) back.focus();
      else canvasRef.current?.focus();
    });

  const scrollToEvidence = (atomId: string) =>
    window.requestAnimationFrame(() =>
      canvasRef.current
        ?.querySelector(`[data-evidence="${CSS.escape(atomId)}"]`)
        ?.scrollIntoView({ block: "center", inline: "center", behavior: "auto" }),
    );

  const selectField = (f: Field | null, evidence = 0) => {
    setGone(false);
    if (!f) return setSel({ field: null, atom: null });
    const region = f.review?.visual_region;
    if (region) {
      const atomId = "atom_id" in region ? region.atom_id : `visual-gap-${region.page_index}-${region.gap_index}`;
      setSel({field:f.path,atom:null,located:{pageIndex:region.page_index,atomId,polygon:region.polygon}});
      setPageIndex(region.page_index);
      scrollToEvidence(atomId);
      return;
    }
    const ev = f.evidence[evidence];
    setSel({ field: f.path, atom: ev?.atom_id ?? null, span:ev?.text_span });
    if (ev) {
      const back = document.activeElement instanceof HTMLElement ? document.activeElement : null;
      setPageIndex(ev.page_index);
      scrollToEvidence(ev.atom_id);
      restoreFocus(back);
    }
  };

  const openedSource = useRef(false);
  useEffect(()=>{
    if(!res || !initialSource || openedSource.current)return;
    openedSource.current=true;
    const target=res.document.pages.find(p=>p.page_index===initialSource.page);
    if(!target || target.outcome==="failed" || res.revision!==initialSource.revision){
      setGone(true);return;
    }
    if(initialSource.atom===null){
      setPageIndex(target.page_index);
      setTab("text");
      return;
    }
    const atom=transcriptRows(target).find(a=>a.atom_id===initialSource.atom);
    if(!atom){setGone(true);return;}
    setTab("text");
    setPageIndex(atom.page_index);
    setSel({field:null,atom:atom.atom_id,located:{pageIndex:atom.page_index,atomId:atom.atom_id,
      polygon:atom.localization==="unavailable"?null:atom.polygon}});
    scrollToEvidence(atom.atom_id);
    window.requestAnimationFrame(()=>document.querySelector('.lines button[aria-pressed="true"]')?.scrollIntoView({block:"nearest"}));
  },[res,initialSource]);

  const openedField = useRef(false);
  useEffect(() => {
    if (!res || !initialField || openedField.current) return;
    openedField.current = true;
    const entry = res.revision === initialField.revision && res.fields[initialField.index];
    if (entry && (!initialField.name || entry.name===initialField.name)) selectField(entry);
    else setGone(true);
  }, [res, initialField]);

  const pickAtom = (a: Atom, point?: Point) => {
    // Lines inside a ruled table are children of their cell, so a cell matches evidence on its own lines.
    const container = a.kind === "cell" || a.kind === "table";
    const line = container ? null : lineOf(a.atom_id);
    const hit = (e: Evidence) => {
      if (e.document_id !== res?.document_id || e.revision !== res?.revision || e.page_index !== a.page_index) return false;
      if (point) return e.localization !== "unavailable" && !!e.polygon && containsPoint(e.polygon, point);
      return e.atom_id === a.atom_id ||
        (line !== null ? lineOf(e.atom_id) === line : atomIndex.get(lineOf(e.atom_id))?.parent_id === a.atom_id);
    };
    const main = fields.find(x => x.evidence.some(hit));
    const other = !main && res ? fields.find(x=>x.alternatives.some(alt=>alt.citation && hit(alt.citation)) &&
      sourceLocations(x,atomIndex,res).some(row=>hit(row.ev))) : undefined;
    const reviewed = !main && !other && res ? fields.find(x=>{
      const ref=x.review?.gross_clause;
      return ref && hit(ref) && reviewedGross(x,atomIndex,res);
    }) : undefined;
    const f = main ?? other ?? reviewed;
    setGone(false);
    if (f) {
      const ev = reviewed?.review?.gross_clause ?? f.evidence.find(hit) ?? (res ? sourceLocations(f,atomIndex,res).find(row=>hit(row.ev))?.ev : undefined);
      if (!visibleFields.includes(f)) {
        if(!inRecord.includes(f))setRecord(null);
        setFieldQuery("");
        setFieldScope("all");
      }
      setSel({ field: f.path, atom: ev?.atom_id ?? a.atom_id, span:ev?.text_span,
        located: other && ev ? {pageIndex:ev.page_index,atomId:ev.atom_id,polygon:ev.polygon} : undefined });
      setTab("fields");
    } else {
      setSel({ field: null, atom: a.atom_id });
      setTab((cur) => (cur === "tables" ? cur : "text"));
    }
    setPageIndex(a.page_index);
  };

  const locate = (l: Locate, span?: Evidence["text_span"]) => {
    const back = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    if (l.magnify && l.polygon?.length) setLens(true);
    setPageIndex(l.pageIndex);
    setSel((s) => ({ ...s, atom: l.atomId, located: l, span }));
    scrollToEvidence(l.atomId);
    restoreFocus(back);
  };

  const jumpTable = (a:Atom) => {
    setVariant(null);setRepairLocation(null);setShowGaps(false);setPane("source");
    if (a.kind==="cell" && cellStatus(a)==="text" && fields.length) {
      pickAtom(a);
      return;
    }
    setTab("tables");setPageIndex(a.page_index);setSel({field:null,atom:a.atom_id});
    scrollToEvidence(a.atom_id);
    window.requestAnimationFrame(()=>{
      const el=document.querySelector<HTMLElement>(a.kind==="table"?
        `[data-table="${CSS.escape(a.atom_id)}"]` : '.table-grid [aria-pressed="true"]');
      el?.scrollIntoView({block:"nearest",inline:"nearest"});
    });
  };
  const downloadTables = can("exports:create") && can("evidence:sensitive") ? ()=>void doExport("xlsx") : undefined;
  const onKey = (e: ReactKeyboardEvent<HTMLDivElement>) => {
    if (typingTarget(e.target) || e.metaKey || e.ctrlKey || e.altKey || document.querySelector("dialog[open]")) return;
    const i = visibleFields.findIndex((f) => f.path === sel.field);
    const key = e.key.toLowerCase();
    if (key === "j" || key === "k") {
      const next = visibleFields[key === "j" ? Math.min(visibleFields.length - 1, i + 1) : Math.max(0, i - 1)];
      if (next) selectField(next);
    } else if (key === "n") {
      const order = [...visibleFields.slice(i + 1), ...visibleFields.slice(0, i + 1)];
      const next = order.find((f) => NEEDS_ATTENTION.has(f.disposition));
      if (next) selectField(next);
    } else if (key === "e" && field) {
      setTab("fields");
      selectField(field);
    } else return;
    e.preventDefault();
  };

  const doExport = async (target:ExportFormat=format) => {
    if (!res || exporting) return;
    setExporting(true);
    setExported(null);
    const expected = sessionGeneration();
    setExportError(null);
    try {
      const { data } = await post<{ artifact_id: string; revision: number; sha256: string; text_layer?:TextLayerReport }>(
        `/api/v1/documents/${res.document_id}/exports`,
        { format:target, revision: res.revision },
      );
      assertSession(expected);
      const url = await artifactUrl(data.artifact_id);
      assertSession(expected);
      const a = document.createElement("a");
      a.href = url;
      a.download = `${res.document_id}-r${data.revision}.${exportFormats[target][1]}`;
      a.click();
      window.setTimeout(() => releaseBlob(url), 10_000);
      setExported({ revision: data.revision, filename: a.download, sha256: data.sha256, layer:data.text_layer });
    } catch (e) {
      setExportError(e);
    } finally {
      setExporting(false);
    }
  };

  const fitWidth = useCallback(() => {
    const box = canvasRef.current?.clientWidth ?? 800;
    if (!page) return;
    const width = rotation % 180 === 0 ? page.width_px : page.height_px;
    const fit = (box - 32) / width;
    setZoom(ZOOMS.reduce((best, z) => (z <= fit && z > best ? z : best), ZOOMS[0] ?? 0.25));
  }, [page, rotation]);
  // Fit the first page to the canvas once; later zoom changes are the user's.
  const fitted = useRef(false);
  useEffect(() => {
    if (!fitted.current && page && canvasRef.current?.clientWidth) {
      fitted.current = true;
      fitWidth();
    }
  }, [page, fitWidth, pane]);

  const resize = (delta: number) => setSideW((w) => Math.max(280, Math.min(720, w + delta)));
  const startDrag = (e: ReactPointerEvent<HTMLButtonElement>) => {
    const x0 = e.clientX;
    const w0 = sideW;
    const move = (ev: PointerEvent) => setSideW(Math.max(280, Math.min(720, w0 - (ev.clientX - x0))));
    const up = () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
  };

  const recovering = stream.reconnecting && <div className="stream-recovery" role="status">
    <strong>{t(stream.waitingForWriter?"stream.writer":"stream.title")}</strong>
    <span>{t("stream.progress",{n:stream.attempt,max:MAX_RECONNECTS})}</span>
    <small>{t("stream.scope")}</small>
  </div>;
  if (!job) return stream.error ? <ErrorBanner error={stream.error} onRetry={stream.retry}/> : recovering || <Loading />;
  const unresolved = fields.filter((f) => f.critical && !RESOLVED.has(f.disposition)).length;
  const lines = page && tab==="text" ? transcriptRows(page) : [];
  const notReadyError = result.error instanceof ApiError && result.error.code === "RESULT_NOT_READY";
  return (
    <div
      className="workbench"
      data-pane={pane}
      data-single-page={!ready || pages.length === 1}
      style={{ ["--side-w" as string]: `${sideW}px` }}
      onKeyDown={onKey}
      tabIndex={-1}
      aria-label={t("app.name")}
    >
      <div className="wb-top">
      <div className="wb-head">
        <Status value={job.status} />
        {res?.office_pdf && <span className="meta" title={"PDF SHA-256 · "+res.office_pdf.sha256}>{t("office.origin")}</span>}
        {job.batch_id ? <BatchSwitcher job={job}/> :
          <span className="mono" title={job.document_id}>{job.document_id}</span>}
        {res ? <span className="meta">{t("workbench.revision", { n: res.revision })}</span> : null}
        {res ? (
          <span className="meta num" data-testid="page-progress">
            {t("workbench.pageProgress", { done: pages.filter((p) => p.outcome === "ok").length, total: pages.length })}
          </span>
        ) : null}
        {res ? (
          <span className={unresolved ? "status warn" : "meta"} data-testid="unresolved">
            {t("workbench.unresolved", { n: unresolved })}
          </span>
        ) : null}
        <span className="meta num">
          {t("jobs.budget")}: {number(job.budget.used_units)} / {number(job.budget.limit_units)}
        </span>
        <span className="spacer" style={{ flex: 1 }} />
        {res?.local_ocr && !res.split && (!job.current_result || job.current_result.job_id===jobId) &&
          can("jobs:create") && can("trace:read") && can("evidence:sensitive") &&
          <LocalReread key={jobId} source={res.local_ocr} jobId={jobId} revision={res.revision} pages={pages.length}
            blocked={turning||!!Object.keys(turns).length}/>}
        <a href={href({ name: "graph", documentId: job.document_id })}>{t("workbench.graph")}</a>
        {res && can("exports:create") && can("evidence:sensitive") ? (
          <div className="export-controls">
            <select aria-label={t("flow.format")} value={format} disabled={exporting} onChange={(e) => setFormat(e.target.value as ExportFormat)}>
              {Object.entries(exportFormats).map(([id, [name]]) => <option key={id} value={id}>{name} · {t(`exportContents.${id as ExportFormat}`)}</option>)}
            </select>
            <button type="button" disabled={exporting} onClick={() => void doExport()}>
              {t("flow.export", {format: format === "evidence" ? t("flow.evidenceFile") : exportFormats[format][0]})}
            </button>
          </div>
        ) : null}
        {format==="searchable_pdf" && res && can("exports:create") && can("evidence:sensitive") &&
          <p className="meta">{t("pdf.layerScope")}</p>}
        {exported?.layer && <div className={exported.layer.skipped_without_bbox||pdfGaps?.length?"banner warn":"banner info"} role="status">
          {t("pdf.report",{n:exported.layer.placed,skipped:exported.layer.skipped_without_bbox})}
          {!!exported.layer.preserved && <p>{t("pdf.preserved",{n:exported.layer.preserved})}</p>}
          {!!exported.layer.region_segments && <p>{t("pdf.regions",{n:exported.layer.region_segments})}</p>}
          {!!pdfGaps?.length && <p>
            {t("pdf.noLayer",{pages:pdfGaps.join(", ")})}
          </p>}
        </div>}
        {exported !== null ? (
          <details className="export-receipt">
            <summary>{t("workbench.exported", { n: exported.revision })}</summary>
            <div><strong>{exported.filename}</strong><span>SHA-256</span><code>{exported.sha256}</code></div>
          </details>
        ) : null}
        <div className="mobile-switch toolbar" role="group" aria-label={t("workbench.panes")} style={{ margin: 0 }}>
          {(["source", "fields", "process"] as Pane[]).map((p) => (
            <button key={p} type="button" aria-pressed={pane === p} onClick={() => {
                setPane(p);
                if (p === "process") setTab("timeline");
                else if (p === "fields" && tab === "timeline") setTab("fields");
              }}>
              {p === "source" ? t("workbench.source") : p === "fields" ? t("workbench.fields") : t("workbench.timeline")}
            </button>
          ))}
        </div>
      </div>
      {recovering}
      {exportError ? (
        <ErrorBanner error={exportError} />
      ) : null}
      {job.current_result && job.current_result.job_id!==jobId && <div className="banner info result-link" role="status">
        {t(res?"record.older":"record.available")}
        <a href={href({name:"workbench",jobId:job.current_result.job_id})}>{t("record.current",{n:job.current_result.revision})} ↗</a>
      </div>}
      {res?.partial ? (
        <div className="banner warn" role="status" style={{ margin: 0 }}>
          {res.split?.ranges.some(r=>!r.template) && !pages.some(p=>p.outcome==="failed") ? t("split.partial") : res.template_route?.reason && res.template_route.reason!=="FAILED_PAGE" ? t("template.suspended") : pages.some(p=>p.outcome==="failed") ? t("state.partial") : t("stop.partial")}
        </div>
      ) : null}
      </div>
      <PageList
        pages={pages}
        current={page?.page_index ?? 0}
        open={pagesOpen}
        onSelect={(i) => {
          setPageIndex(i);
          if (pagesOpen) {
            setPagesOpen(false);
            window.requestAnimationFrame(() => document.querySelector<HTMLElement>(".pages-toggle")?.focus());
          }
        }}
      />
      <div className="wb-canvas" ref={canvasRef} tabIndex={-1}>
        {ready && <div className="toolbar canvas-tools">
          <button
            type="button"
            className="pages-toggle"
            aria-expanded={pagesOpen}
            aria-controls="wb-pages"
            onClick={() => setPagesOpen((o) => !o)}
          >
            {t("workbench.pages")}
          </button>
          <button
            type="button"
            aria-label={t("common.prev")}
            disabled={!page || page.page_index === 0}
            onClick={() => setPageIndex((i) => Math.max(0, i - 1))}
          >
            ‹
          </button>
          <button
            type="button"
            aria-label={t("common.next")}
            disabled={!page || page.page_index >= pages.length - 1}
            onClick={() => setPageIndex((i) => Math.min(pages.length - 1, i + 1))}
          >
            ›
          </button>
          <button type="button" aria-label={t("workbench.zoomOut")} onClick={() => setZoom((z) => ZOOMS[Math.max(0, ZOOMS.indexOf(z) - 1)] ?? z)}>
            −
          </button>
          <span className="num meta">{Math.round(zoom * 100)}%</span>
          <button type="button" aria-label={t("workbench.zoomIn")} onClick={() => setZoom((z) => ZOOMS[Math.min(ZOOMS.length - 1, ZOOMS.indexOf(z) + 1)] ?? z)}>
            +
          </button>
          <button type="button" onClick={fitWidth}>
            {t("workbench.fit")}
          </button>
          <button type="button" disabled={turning || !page?.render_artifact_id} onClick={turnPage}>
            <span aria-hidden="true">⟳ </span>
            <span className="sr-only">{t("workbench.rotate")} · </span>
            <span className="num">{rotation}°</span>
          </button>
          <label style={{ margin: 0, fontWeight: 400 }}>
            <input type="checkbox" checked={showLines} onChange={(e) => setShowLines(e.target.checked)} style={{ minHeight: 0 }} />{" "}
            {t("workbench.overlay")}
          </label>
          {!!pageCoverage?.gap_regions.length && page?.render_artifact_id && <label className="coverage-toggle">
            <input type="checkbox" checked={showGaps} onChange={e => setShowGaps(e.target.checked)}/>
            {t("process.gaps", { n: pageCoverage.gap_regions.length })}
          </label>}
          <button type="button" aria-pressed={lens} disabled={!lens && !highlights.length}
            title={t("lens.hint")} onClick={()=>setLens(!lens)}>{t("lens.title")}</button>
          {page ? <span className="meta">{t("workbench.page", { n: page.page_index + 1 })}</span> : null}
          {res?.page_languages && <PageLanguage key={jobId} jobId={jobId} entries={res.page_languages} index={pageIndex} jump={setPageIndex}
            editable={!res.split && (!job.current_result || job.current_result.job_id===jobId) &&
              can("trace:read") && can("jobs:create") && can("evidence:sensitive")}
            blocked={turning||!!Object.keys(turns).length}/>}
          {page && res && job.profile==="cpu" && (res.scan_options||page.deskew) &&
            <DeskewCompare key={jobId+":"+pageIndex} page={page} jobId={jobId} highlights={highlights}
              editable={!!res.scan_options && !res.split && (!job.current_result || job.current_result.job_id===jobId) &&
                can("trace:read") && can("jobs:create") && can("evidence:sensitive")}
              blocked={turning||!!Object.keys(turns).length}/>}
          {page?.orientation && <OrientationDetails page={page} pages={pages} jump={setPageIndex}/>}
          {!!page?.applied_turn && !page.orientation && <span className="turn-applied">{t("turns.applied",{n:page.applied_turn})}</span>}
          {res && <PageTurns key={jobId+JSON.stringify(turns)} jobId={jobId} turns={turns} clear={()=>setTurns({})}
            jump={setPageIndex} locked={turning} setLocked={setTurning}
            editable={!res.split && (!job.current_result || job.current_result.job_id===jobId) &&
              can("trace:read") && can("jobs:create") && can("evidence:sensitive")}/>}
        </div>}
        {!ready && !result.error ? (
          <RunProgress job={job} mayUpload={can("jobs:create")} open={step=>{
            setFocusNode(step); setTab("timeline"); setPane("process");
          }}/>
        ) : null}
        {result.error && !notReadyError ? <ErrorBanner error={result.error} onRetry={result.reload} /> : null}
        {page ? (
          <PageCanvas
            key={page.render_artifact_id ?? page.page_index}
            page={page}
            zoom={zoom}
            rotation={rotation}
            showLines={showLines}
            lens={lens} closeLens={()=>setLens(false)}
            repairTarget={tab === "timeline" && repairLocation?.page === page.page_index ? repairLocation.target : null}
            repairBox={tab === "timeline" && repairLocation?.page === page.page_index ? repairLocation.box : null}
            gaps={showGaps ? pageCoverage?.gap_regions : undefined}
            highlights={highlights}
            selectedAtom={sel.atom}
            onPick={pickAtom}
          />
        ) : null}
        {variant ? <VariantImage variant={variant} zoom={zoom} onClose={() => setVariant(null)} /> : null}
      </div>
      <aside className="wb-side" aria-label={t("workbench.fields")}>
        <button
          type="button"
          className="resizer"
          role="separator"
          aria-orientation="vertical"
          aria-label={t("workbench.resize")}
          aria-valuenow={sideW}
          aria-valuemin={280}
          aria-valuemax={720}
          onPointerDown={startDrag}
          onKeyDown={(e) => {
            if (e.key === "ArrowLeft") resize(16);
            else if (e.key === "ArrowRight") resize(-16);
            else return;
            e.preventDefault();
            e.stopPropagation();
          }}
        />
        <div className="tabs" role="tablist">
          {TABS.map((k) => (
            <button
              key={k}
              type="button"
              role="tab"
              id={`tab-${k}`}
              aria-selected={tab === k}
              aria-controls="wb-tabpanel"
              onClick={() => {setFieldReview(undefined);setTab(k);}}
            >
              {t(`workbench.${k}`)}
            </button>
          ))}
        </div>
        <div className="tabpanel" id="wb-tabpanel" role="tabpanel" aria-labelledby={`tab-${tab}`}>
          {gone ? (
            <div className="banner warn" role="status">
              {t(initialSource || initialField?.name?"locator.gone":"workbench.selectionGone")}
            </div>
          ) : null}
          {tab==="fields" && res && !fields.length && tables.length>0 && <div className="table-tools">
            <strong>{t("grid.found",{n:tables.length})}</strong>
            <small>{t("grid.independent")}</small>
            <button type="button" onClick={()=>jumpTable(tables[0]!.table)}>{t("grid.open")}</button>
            {downloadTables&&<button type="button" disabled={exporting} onClick={downloadTables}>{t("grid.xlsx")}</button>}
          </div>}
          {tab==="fields" && res && <SplitRecords historical={!!job.current_result && job.current_result.job_id!==jobId} key={jobId+res.revision_sha256} result={res} index={pageIndex} active={record}
            filter={i=>{setRecord(i);setFieldQuery("");setFieldScope("all");setSel({field:null,atom:null});}}
            jump={(i,atom)=>{
              setVariant(null);setRepairLocation(null);setShowGaps(false);setPane("source");
              setPageIndex(i);setSel({field:null,atom:atom??null});
              if(atom)scrollToEvidence(atom);
            }}/>}
          {tab==="fields" && res?.body_route && <details className="template-route" open data-review={!res.body_route.label}>
            <summary>{t("body.title")} · {res.body_route.label || t("template.hold")}{res.body_route.version && " · v"+res.body_route.version}</summary>
            <div>
              <p>{res.body_route.reason?t(`template.${res.body_route.reason}`):t("body.matched")}</p>
              {res.body_route.repeated_header && <p>{t("body.linked")}</p>}
              {res.body_route.pages.map(v=><button type="button" key={v.page_index} onClick={()=>{
                setPageIndex(v.page_index);setVariant(null);setRepairLocation(null);setShowGaps(false);setPane("source");
              }}>{t("workbench.page",{n:v.page_index+1})} · {v.rules.map(n=>t("body.rule",{n:n+1})).join(" / ")}</button>)}
              {res.body_route.atoms.map((id,i)=>{
                const atom=pages[0]?.atoms.find(a=>a.atom_id===id);
                if(!atom?.text)return null;
                return <button type="button" key={i} onClick={()=>{
                  setVariant(null);setRepairLocation(null);setShowGaps(false);setPane("source");
                  locate({pageIndex:0,atomId:id,polygon:atom.polygon});
                }}>{t(i?"body.second":"body.first")} · {atom.text.slice(0,42)}</button>;
              })}
            </div>
          </details>}
          {tab==="fields" && res?.template_route && <TemplateRoute key={jobId} result={res} index={pageIndex} focus={ev=>{
            setVariant(null);setRepairLocation(null);setShowGaps(false);setPane("source");
            locate({pageIndex:ev.page_index,atomId:ev.atom_id,polygon:ev.polygon});
          }} jump={index=>{
            setPageIndex(index);setSel({field:null,atom:null});setVariant(null);setRepairLocation(null);setShowGaps(false);setPane("source");
          }}/>}
          {tab === "fields" ? (
            res && fields.length === 0 ? (
              !res.body_route && !res.template_route && !tables.length && <div className="empty">{t("workbench.noFields")}</div>
            ) : (
              <>
                {res && unfilled.length>0 && can("evidence:sensitive") && can("reviews:read") &&
                  (!job.current_result || job.current_result.job_id===jobId) &&
                  <section className="field-gaps" aria-label={t("workbench.noValue")}>
                    <strong>{t("workbench.noValueCount",{n:unfilled.length,total:critical.length})}</strong>
                    <p>{t(unfilled.length===critical.length ? "workbench.checkTemplate":"workbench.checkOriginal")}</p>
                    <div>{unfilled.map(f=><button key={f.path} type="button" title={f.path} onClick={()=>{
                      setFieldQuery(""); setFieldScope("all"); selectField(f);
                      setFieldReview({path:f.path,revision:res.revision});
                      setTab("reviews");setPane("fields");
                    }}>{fieldLabel(f) || f.path} <span aria-hidden="true">→</span></button>)}</div>
                  </section>}
                <ReceiptCheck fields={fields} prefix={recordPrefix} selected={sel.field} select={f=>{
                  setFieldQuery("");setFieldScope("all");selectField(f);
                }}/>
                <div className="field-tools"><div className="search-control"><Icon name="search" size={14}/><input type="search" aria-label={t("workbench.find")} placeholder={t("workbench.findHint")} value={fieldQuery} onChange={(e) => setFieldQuery(e.target.value)}/></div><select aria-label={t("workbench.fieldScope")} value={fieldScope} onChange={e => {
                  setFieldScope(e.target.value); setSel({field: null, atom: null});
                }}>
                  <option value="all">{t("workbench.allFields")}</option>
                  <option value="attention">{t("workbench.onlyIssues")}</option>
                  <option value="missing">{t("workbench.missingCritical", {n: missingCritical.length})}</option>
                </select><span className="meta num">{t("workbench.fieldCount", { shown: visibleFields.length, total: inRecord.length })}</span></div>
                <p className="meta">{t("workbench.keys")}</p>
                {res && !res.verification.auto_accept ? (
                  <p className="meta">
                    {t("workbench.autoAcceptOff", { reason: res.verification.auto_accept_reason?.split(";").map(code => reviewReason(code.replace(/^drift:/, ""), t)).join(" · ") ?? "—" })}
                  </p>
                ) : null}
                <div className="field-list" data-inspecting={Boolean(field)} ref={fieldListRef}>
                <table className="data" aria-label={t("workbench.fields")}>
                  <thead>
                    <tr>
                      <th>{t("schema.name")}</th>
                      <th>{t("workbench.value")}</th>
                      <th>{t("jobs.status")}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {visibleFields.map((f) => (
                      <tr key={f.path} className="clickable" aria-selected={f.path === sel.field} onClick={() => selectField(f)}>
                        <td>
                          <button type="button" className="link field-name" onClick={(event) => { event.stopPropagation(); selectField(f); }}>
                            {fieldLabel(f) && <strong>{fieldLabel(f)}</strong>}
                            <span className="mono">{f.name}</span>
                          </button>
                          {f.critical ? <span aria-label={t("workbench.critical")}> *</span> : null}
                        </td>
                        <td>
                          <Value v={f.normalized} />
                          {f.evidence.length > 0 && <div className="meta num">
                            {t("workbench.citedPages", {pages: [...new Set(f.evidence.map(ref => ref.page_index + 1))].join(", ")})}
                          </div>}
                          {f.reasons.includes("ROLE_MISMATCH:qualified_label") &&
                            <div className="meta">{t("workbench.otherRole")}</div>}
                        </td>
                        <td>
                          <Status kind="disposition" value={fieldStatus(f)} />
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                </div>
                {!visibleFields.length ? <div className="empty">{t("workbench.noMatch")}</div> : null}
                {field && res ? (
                  <>
                  {can("reviews:read") && (field.review || ["needs_review","missing","unsupported","unreadable"].includes(field.disposition)) &&
                    <button type="button" className="field-review-link" onClick={()=>{
                      setFieldReview({path:field.path,revision:res.revision});
                      setTab("reviews");setPane("fields");
                    }}>{t("workbench.reviewField")} · <bdi>{field.path}</bdi> <span aria-hidden="true">→</span></button>}
                  <FieldDetail
                    readingRows={readingRows}
                    locateReading={(atom,c)=>{
                      setPageIndex(c.page_index);setRepairLocation(null);setShowGaps(false);setVariant(null);
                      setSel({field:field.path,atom,located:{pageIndex:c.page_index,atomId:atom??c.candidate_id,polygon:c.polygon,transcript:c.text}});
                      setLens(true);setPane("source");scrollToEvidence(atom??c.candidate_id);
                    }}
                    identity={res} activeSpan={sel.span} page={pageIndex}
                    atoms={atomIndex} active={sel.atom}
                    field={field}
                    fields={fields}
                    onSelectField={selectField}
                    pages={pages}
                    variant={variant}
                    onOriginal={(ev) => {
                      setVariant(null);
                      locate({ pageIndex: ev.page_index, atomId: ev.atom_id, polygon: ev.polygon ?? null },ev.text_span);
                    }}
                    onEvidence={(i) => {
                      setVariant(null);
                      selectField(field, i);
                    }}
                    onVariant={(v) => {
                      if (v) setPageIndex(v.pageIndex);
                      setVariant(v);
                    }}
                  />
                  </>
                ) : null}
              </>
            )
          ) : null}
          {tab === "parsed" && res && <DocumentEvidence pages={pages} selected={sel.atom}
            key={res.document_id+":"+res.revision} jump={atom=>{
              setVariant(null);setRepairLocation(null);setShowGaps(false);setPane("source");
              setSel({field:null,atom:atom.atom_id});
              locate({pageIndex:atom.page_index,atomId:atom.atom_id,
                polygon:atom.localization==="unavailable"?null:atom.polygon});
            }}/>}
          {tab === "parsed" && res && page ? <ParsedPage
            key={`${res.document_id}/${res.revision}/${page.page_index}`}
            documentId={res.document_id} revision={res.revision} pageIndex={page.page_index}
            onLocate={locate}
          /> : null}
          {tab === "text" ? (
            <>
              <h3>{t("workbench.overlayList")}</h3>
              <ol className="lines">
                {lines.map((a) => (
                  <li key={a.atom_id}>
                    <button
                      type="button"
                      className="link"
                      aria-pressed={sel.atom === a.atom_id}
                      onClick={() => pickAtom(a)}
                    >
                      {a.text || "—"}
                    </button>
                    {!a.polygon ? <span className="meta"> ({a.localization})</span> : null}
                  </li>
                ))}
              </ol>
            </>
          ) : null}
          {tab === "tables" && page && res ? <TablesView key={res.document_id+":"+res.revision} documentId={res.document_id} revision={res.revision} tables={tables} current={page.page_index} selected={sel.atom} onPick={jumpTable} download={downloadTables} busy={exporting} /> : null}
          {tab === "revisions" && res ? <Revisions key={JSON.stringify([res.document_id,res.revision,initialCompare])} initialCompare={initialCompare} documentId={res.document_id} revision={res.revision} jump={(index,id)=>{
            const atom=atomIndex.get(id);
            if(!atom || atom.page_index!==index)return;
            setVariant(null);setRepairLocation(null);setShowGaps(false);setPane("source");
            setSel({field:null,atom:id});
            locate({pageIndex:index,atomId:id,polygon:atom.localization==="unavailable"?null:atom.polygon});
          }} inspect={path=>{
            const match=fields.find(f=>f.path===path);
            if(!match)return;
            const part=res.split?.ranges.find(r=>path.startsWith(`records[${r.index}].`));
            setRecord(part?.index??null);setFieldQuery("");setFieldScope("all");
            setVariant(null);setRepairLocation(null);setShowGaps(false);
            if(part)setPageIndex(part.start);
            setTab("fields");selectField(match);
          }}/> : null}
          {tab === "json" ? (
            <pre className="json">
              {JSON.stringify(field ?? { revision: res?.revision, fields: fields.slice(0, 200) }, null, 2)}
            </pre>
          ) : null}
          {tab === "timeline" && res && <CriticalChecks fields={fields} open={target=>{
            setRecord(null);setFieldScope("all");setFieldQuery("");setFieldReview(undefined);
            setRepairLocation(null);setShowGaps(false);setVariant(null);
            setTab("fields");setPane("fields");selectField(target);
          }}/>}
          {tab==="timeline" && res && !res.split && (!job.current_result || job.current_result.job_id===jobId) &&
            can("reviews:read") && can("evidence:read") && can("evidence:sensitive") &&
            fields.filter(identityIssue).map(target=>
              <IdentityReviewPath key={target.path} field={target} result={res} atoms={atomIndex}
                page={pageIndex} active={sel.atom} span={sel.span}
                locate={ev=>{
                  setRepairLocation(null);setShowGaps(false);setVariant(null);
                  locate({pageIndex:ev.page_index,atomId:ev.atom_id,polygon:ev.polygon??null,magnify:true},ev.text_span);
                  setPane("source");
                }}
                review={()=>{
                  setRepairLocation(null);setShowGaps(false);setVariant(null);
                  setFieldReview({path:target.path,revision:res.revision,fromTimeline:true});
                  selectField(target);setTab("reviews");setPane("fields");
                }}/> )}
          {tab==="timeline" && res && heldAmount && !res.split && (!job.current_result || job.current_result.job_id===jobId) &&
            can("reviews:read") && can("evidence:read") && can("evidence:sensitive") &&
            <AmountReviewPath page={pageIndex} field={heldAmount} result={res} atoms={atomIndex} active={sel.atom} span={sel.span}
              locate={ev=>{
                setRepairLocation(null);setShowGaps(false);setVariant(null);
                locate({pageIndex:ev.page_index,atomId:ev.atom_id,polygon:ev.polygon??null,magnify:true},ev.text_span);
                setPane("source");
              }}
              review={()=>{
                setRepairLocation(null);setShowGaps(false);setVariant(null);
                setFieldReview({path:heldAmount.path,revision:res.revision,fromTimeline:true});
                selectField(heldAmount);setTab("reviews");setPane("fields");
              }}/> }
          {tab === "timeline" && res && <section className="page-outcomes" aria-label={t("process.pages")}>
            <h3>{t("process.pages")}</h3>
            <ul>{pages.map(p => {
              const cov = res.verification.coverage?.[p.page_index];
              const issueKey = `inputError.${p.failure_reason}`;
              const key = `process.coverage.${cov?.status ?? "unknown"}`;
              return <li key={p.page_index}>
                <div><strong>{t("workbench.page", { n: p.page_index + 1 })}</strong>
                  {p.outcome && <Status value={p.outcome === "ok" ? "succeeded" : p.outcome}/>}
                  <p>{cov?.truncated ? t("process.truncated") : hasKey(key) ? t(key) : t("process.coverage.unknown")}
                    {!!cov?.gap_regions.length && <> · {t("process.gaps", { n: cov.gap_regions.length })}</>}
                  </p>
                  {p.failure_reason && hasKey(issueKey) && <p>{t(issueKey)}</p>}
                  {p.failure_reason && <code>{p.failure_reason}</code>}
                </div>
                {p.render_artifact_id && <button type="button" aria-label={t("process.openPage", { n: p.page_index + 1 })}
                  onClick={() => { setPageIndex(p.page_index); setRepairLocation(null); setShowGaps(true); setSel({ field: null, atom: null });
                    setVariant(null); setPane("source"); }}>
                  {t("workbench.source")}
                </button>}
              </li>;
            })}</ul>
          </section>}
          {tab === "timeline" && res?.verification?.drift?.features?.language && <p className="meta">
            {t("workbench.runLanguage", {language: res.verification.drift.features.language.split("@").at(-1)??"—"})}
          </p>}
          {tab === "timeline" ? <Timeline key={jobId} currentPage={pageIndex} readingRows={readingRows} result={res??undefined}
            refresh={()=>setRefresh(n=>n+1)} locate={locate}
            locateField={res ? path=>{
              const target=fields.find(f=>f.path===path);
              if (!target) return;
              setRecord(null);setFieldScope("all");setFieldQuery("");setFieldReview(undefined);
              setVariant(null);setRepairLocation(null);setShowGaps(false);
              setTab("fields");setPane("fields");selectField(target);
            } : undefined}
            reviewBand={res ? (path,regionPage)=>{
              setPageIndex(regionPage);setRepairLocation(null);setShowGaps(false);setVariant(null);
              setFieldReview({path,revision:res.revision,regionPage});
              setTab("reviews");setPane("fields");
            } : undefined}
            reviewDate={res ? ()=>{
              setFieldReview({path:"sign_date",revision:res.revision});
              setTab("reviews");setPane("fields");
            } : undefined}
            locateReading={(atom,c)=>{
              setPageIndex(c.page_index); setRepairLocation(null); setShowGaps(false); setVariant(null);
              // A spanning candidate has its own line polygon, but no unique cell anchor.
              const highlightId=atom??c.candidate_id;
              setSel({field:null,atom,located:{pageIndex:c.page_index,atomId:highlightId,polygon:c.polygon,transcript:c.text}});
              setLens(true); setPane("source"); scrollToEvidence(highlightId);
            }} onPage={(index,gaps=false) => {
            setPageIndex(index); setRepairLocation(null); setShowGaps(gaps); setVariant(null);
            setSel({field:null, atom:null}); setPane("source");
          }} sources={new Set(pages.filter(p => p.render_artifact_id).map(p => p.page_index))}
            onRepairLocation={loc => {
              setPageIndex(loc.page); setRepairLocation(loc); setShowGaps(false); setVariant(null);
              setSel({ field: null, atom: null }); setPane("source");
            }} focusNode={focusNode} jobId={jobId} live={job} ready={!!res} onResult={(view) => { setTab(view); setPane("fields"); }} /> : null}
          {tab === "reviews" ? (
            <JobReviews fields={fields} key={JSON.stringify([jobId,fieldReview])} fieldReview={fieldReview}
              exitFilter={()=>setFieldReview(undefined)} backToField={()=>{
                setFieldReview(undefined);
                if(fieldReview?.regionPage!==undefined || fieldReview?.fromTimeline){setTab("timeline");return;}
                setTab("fields");
                if(field)selectField(field);
              }}
              jobId={jobId} batchId={job.batch_id} initialAmounts={!fieldReview && initialTab==="amounts"}
              initialReview={fieldReview ? undefined : initialReview}
              initialPending={!fieldReview && !initialReview && (initialTab === "reviews" || initialTab === "conflicts")}
              initialConflicts={!fieldReview && initialTab === "conflicts"} onLocate={locate} onDone={() => setRefresh((n) => n + 1)} />
          ) : null}
        </div>
      </aside>
      <div className="wb-foot" role="region" aria-label={t("jobs.progress")} tabIndex={0}>
        <button type="button" className="timeline-trigger" aria-label={t("workbench.processOpen")} onClick={() => { setTab("timeline"); setPane("process"); }}><Icon name="layers" size={14}/>{t("workbench.timeline")}</button>
        {job.nodes.map((n) => (
          <button type="button" key={`${n.node_id}-${n.attempt}`} className="stage-chip" onClick={() => {
            setFocusNode({ id: n.node_id, attempt: n.attempt }); setTab("timeline"); setPane("process");
          }}>
            <span>{n.node_id.startsWith("recognize#")?t("retry.title"):evidenceLabel(n.node_id, t)}</span> <Status value={n.status} />
          </button>
        ))}
      </div>
    </div>
  );
}
