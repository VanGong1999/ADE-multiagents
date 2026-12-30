import { useLayoutEffect, useRef, useState } from "react";

import { ApiError, downloadUrl, releaseBlob } from "../api/client";
import { exportFormats, type ExportFormat } from "../api/exportFormats";
import type { JobSummary } from "../api/types";
import { href } from "../router";
import { useSession } from "../session";
import { useI18n } from "../i18n";
import { readingIssues } from "./pageComparison";
import { ErrorBanner } from "./common";

interface DownloadRow {
  target:string;
  name:string;
  jobId:string|null;
  pendingReason?:string;
}

export function BatchDownload({ selected, jobs, latest=false, refresh, scope }: {
  selected:string[];
  jobs:JobSummary[];
  latest?:boolean;
  refresh?:()=>void;
  scope?:DownloadRow[];
}) {
  const { t, locale } = useI18n();
  const {can} = useSession();
  const canReview = can("reviews:read");
  const [includeBook,setWorkbook] = useState(false);
  const workbook = canReview && includeBook;
  const [includeCells,setCells] = useState(false);
  const cells = workbook && includeCells;
  const [includeConflicts,setConflicts] = useState(false);
  const conflicts = workbook && includeConflicts;
  const chosen = jobs.filter(j=>selected.includes(j.job_id));
  const omitted=scope?.flatMap((row,index)=>{
    if(row.jobId && selected.includes(row.jobId))return [];
    const job=jobs.find(j=>j.job_id===row.jobId);
    const reason=row.pendingReason ?? (job?.result_revision!=null ? t("batchDownload.unchecked")
      : job?.status==="failed" ? t("status.failed")
      : job?.status==="cancelled" ? t("status.cancelled")
      : t("batchDownload.notReady"));
    return [{...row,index,reason}];
  });
  const partial=chosen.filter(j=>j.status==="partial");
  const records=chosen.reduce((n,j)=>n+(j.record_summary?.records??0),0);
  const skipped=chosen.reduce((n,j)=>n+(j.record_summary?.skipped??0),0);
  const historical = chosen.filter(j=>j.current_result && j.current_result.job_id!==j.job_id);
  const unknown = selected.length-chosen.filter(j=>j.pending_reviews!=null).length;
  const reported = chosen.flatMap(j=>j.progress?.first_read ? [j.progress.first_read] : []);
  const issues = readingIssues(reported);
  const pages = reported.reduce((sum,r)=>sum+r.pages,0);
  const dual = reported.reduce((sum,r)=>sum+r.dual_ocr_pages,0);
  const pending = chosen.reduce((n,j)=>n+(j.pending_reviews??0),0);
  const alerts = chosen.reduce((n,j)=>n+(j.amount_review?.pending??0),0);
  const [format, setFormat] = useState<ExportFormat>("json");
  const [exportError, setExportError] = useState<unknown>(null);
  const [exporting, setExporting] = useState(false);
  const selection = JSON.stringify([selected,format,workbook ? locale : null,cells,conflicts,latest,
    chosen.map(j=>[j.job_id,j.result_revision,j.current_result?.job_id,j.review_snapshot,j.pending_reviews,j.amount_review?.pending])]);
  const [receipt, setReceipt] = useState<{name: string; sha256: string|null; selection:string; gaps:string[]} | null>(null);
  const exportController = useRef<AbortController | null>(null);
  const [stopped,setStopped] = useState<"changed"|"manual"|null>(null);
  const stopDownload = (reason:"changed"|"manual") => {
    const active = exportController.current;
    if (!active) return;
    exportController.current = null;
    active.abort();
    setExporting(false);
    setStopped(reason);
  };
  // The server may still finish building the old archive. Never save it under
  // a changed selection, even if the response is already being read.
  useLayoutEffect(() => {
    stopDownload("changed");
    setExportError(null);
  }, [selection]);
  useLayoutEffect(() => () => exportController.current?.abort(), []);
  const exportBatch = async () => {
    if (!selected.length || exportController.current) return;
    const ctl = new AbortController();
    exportController.current = ctl;
    setStopped(null);
    setExporting(true);
    setReceipt(null);
    setExportError(null);
    try {
      const snapshots = Object.fromEntries(chosen.filter(j=>j.review_snapshot).map(j=>[j.job_id,j.review_snapshot]));
      const { url, sha256, pdfGaps } = await downloadUrl("/api/v1/exports/batch", "POST", {
        body: { job_ids: selected, format, ...(canReview?{review_snapshots:snapshots}:{}), ...(latest?{require_latest:true}:{}), ...(workbook?{workbook_locale:locale}:{}), ...(cells?{include_table_cells:true}:{}), ...(conflicts?{include_ocr_conflicts:true}:{}) }, signal: ctl.signal,
      });
      if (ctl.signal.aborted) { releaseBlob(url); return; }
      const link = document.createElement("a");
      link.href = url;
      link.download = `omniocr-${selected.length}-${format}${workbook?"-summary":""}.zip`;
      link.click();
      const gaps=(pdfGaps??[]).map(i=>String(i).padStart(2,"0")+" · "+(chosen.find(j=>j.job_id===selected[i-1])?.filename??selected[i-1]??""));
      setReceipt({name: link.download, sha256, selection, gaps});
      window.setTimeout(() => releaseBlob(url), 10_000);
    } catch (err) {
      if (!ctl.signal.aborted) setExportError(err);
    } finally {
      if (exportController.current === ctl) {
        exportController.current = null;
        if (!ctl.signal.aborted) setExporting(false);
      }
    }
  };
  // Preserve workbook options across queue refreshes.
  if (!jobs.some(job=>job.result_revision!=null)) return null;
  return <>
    <div className="batch-export-bar">
      <label>{t("flow.format")} <select value={format} disabled={exporting} onChange={e => setFormat(e.target.value as ExportFormat)}>
        {Object.entries(exportFormats).map(([id, [name]]) => <option key={id} value={id}>{name}</option>)}
      </select></label>
      {canReview && <label className="book-toggle">
        <input type="checkbox" disabled={exporting} checked={workbook}
          onChange={e=>{setWorkbook(e.target.checked);setCells(false);setConflicts(false);}}/>
        {t("batchDownload.book")}
      </label>}
      {workbook && <label className="book-toggle">
        <input type="checkbox" disabled={exporting} checked={cells}
          onChange={e=>setCells(e.target.checked)}/>
        {t("batchDownload.cells")}
      </label>}
      {workbook && <label className="book-toggle">
        <input type="checkbox" disabled={exporting} checked={conflicts}
          onChange={e=>setConflicts(e.target.checked)}/>
        {t("batchDownload.conflicts")}
      </label>}
      <button type="button" className="primary" disabled={exporting || !selected.length} onClick={() => void exportBatch()}>
        {exporting ? t("batchDownload.building") : t("batchDownload.export", { n: selected.length })}
      </button>
      {exporting && <button type="button" onClick={()=>stopDownload("manual")}>{t("batchDownload.stop")}</button>}
      {stopped && <p className="banner warn" role="status">
        {t(stopped==="changed"?"batchDownload.changed":"batchDownload.stopped")}
      </p>}
      {scope && omitted && omitted.length>0 && <details className="download-omissions">
        <summary>{t("batchDownload.omissions",{n:omitted.length,total:scope.length,selected:selected.length})}</summary>
        <p>{t("batchDownload.omissionsHelp")}</p>
        {omitted.map(row=><button type="button" key={row.target} aria-controls={row.target}
          onClick={()=>{
            const target=document.getElementById(row.target);
            target?.focus({preventScroll:true});
            target?.scrollIntoView({block:"center",inline:"nearest"});
          }}>
          <span>{row.index+1}</span><bdi>{row.name}</bdi><strong>{row.reason} ↓</strong>
        </button>)}
      </details>}
      {partial.length>0 && <p className="banner warn" role="status">
        {t("batchDownload.partial",{n:partial.length})} {t("batchDownload.issues")} {partial.map(j=>
          <a key={j.job_id} href={href({name:"workbench",jobId:j.job_id,tab:"timeline"})}>{j.filename??j.job_id} ↗ </a>)}
      </p>}
      {selected.length>0 && format==="searchable_pdf" && <p className="meta">{t("pdf.layerScope")}</p>}
      {selected.length>0 && (workbook || pending>0 || historical.length>0 || unknown>0 || pages>0) &&
        <div className="book-preview" data-testid="export-check">
        {workbook && <>
        <div><strong>summary.xlsx</strong><span>{t("batchDownload.tabs")}</span></div>
        <small>{t("batchDownload.crossings")}</small>
        {conflicts && <p>{t("batchDownload.conflictsHint")}</p>}
        {cells&&<p>{t("batchDownload.cellHint")}</p>}
        {records>0&&<p>{t("record.book",{n:records,skipped})}</p>}
        <small>{t("batchDownload.contents")} {t("batchDownload.firstPass")}</small>
        </>}
        {pending>0 && <p>{t("batchDownload.review",{n:pending,alerts})}</p>}
        {historical.length>0 && <p>{t("batchDownload.old",{n:historical.length})}</p>}
        {unknown>0 && <p>{t("batchDownload.unknown",{n:unknown})}</p>}
        {pages>0 && <small>{t("batchDownload.coverage",{files:reported.length,total:selected.length,n:dual,pages})}</small>}
        {issues.affected>0 && <p>{t("firstRead.issues",issues)} {t("firstRead.issueHelp")}</p>}
        <details className="export-selection">
          <summary>{t("batchDownload.check",{n:selected.length})}</summary>
          {selected.map(id=>{
            const job=chosen.find(j=>j.job_id===id);
            if(!job) return <div key={id}>{t("batchDownload.unavailable")}</div>;
            const receipt=job.progress?.first_read;
            const step=job.progress?.steps?.find(s=>s.node_id==="recognize");
            return <div key={id}>
              <a href={href({name:"workbench",jobId:id})}>{job.filename??id} · v{job.result_revision}</a>
              {historical.includes(job) && <strong>{t("record.history")}</strong>}
              <span>{job.pending_reviews==null?t("batchDownload.unavailable"):t("upload.reviewCount",{n:job.pending_reviews})}</span>
              {receipt && step && <a href={href({name:"workbench",jobId:id,tab:"timeline",focus:{id:step.node_id,attempt:step.attempt,issue:receipt.issues?.affected?"affected":undefined}})}>
                {t("firstRead.dual",{n:receipt.dual_ocr_pages,total:receipt.pages})}
                {receipt.issues && " · "+t("firstRead.issueCount",{n:receipt.issues.affected})} ↗
              </a>}
            </div>;
          })}
        </details>
      </div>}
    </div>
    {receipt?.selection===selection && receipt.gaps.length>0 && <p className="banner warn" role="alert">
      {t("pdf.batchGaps",{files:receipt.gaps.join(" · ")})}
    </p>}
    {receipt?.selection===selection && receipt.sha256 && <details className="batch-receipt"><summary>{t("batchDownload.receipt")} · {receipt.name}</summary><code>SHA-256 {receipt.sha256}</code></details>}
    {exportError instanceof ApiError && exportError.code==="RASTER_PAGE_LIMIT" && format==="searchable_pdf" ?
      <div className="banner warn" role="alert">{t("state.rasterPageLimit")}
        <button type="button" onClick={()=>{setFormat("xlsx");setExportError(null);}}>{t("batchDownload.toExcel")}</button>
      </div> : exportError instanceof ApiError && exportError.code==="EXPORT_TOO_LARGE" && conflicts ?
      <div className="banner warn" role="alert">{t("batchDownload.largeConflicts")}
        <button type="button" onClick={()=>{setConflicts(false);setExportError(null);}}>{t("batchDownload.removeConflicts")}</button>
      </div> : exportError instanceof ApiError && exportError.code==="EXPORT_TOO_LARGE" && cells ?
      <div className="banner warn" role="alert">{t("batchDownload.largeTables")}
        <button type="button" onClick={()=>{setCells(false);setExportError(null);}}>{t("batchDownload.removeCells")}</button>
      </div> : exportError instanceof ApiError && ["REVISION_MISMATCH","BATCH_CHANGED"].includes(exportError.code) && refresh ?
      <div className="banner warn batch-stale" role="alert">{t("record.changed")}
        <button type="button" onClick={()=>{setExportError(null);refresh();}}>{t("record.refresh")}</button>
      </div> : exportError ? <ErrorBanner error={exportError}/> : null}
  </>;
}
