import { ReadIssueFilters } from "./ReadIssueFilters";
import type { ReadIssue } from "../router";
import { ocrLabel } from "./ocrLabel";
import { useState } from "react";

import { readFailures, type TraceNode } from "../api/types";
import { useI18n } from "../i18n";

const engines: Record<string,string> = {
  E01:"MinerU", E02:"GLM-OCR", E03:"PaddleOCR-VL", E04:"PP-OCRv5 Mobile", E09:"Tesseract",
};

export function FirstReadPages({node, sources, onPage, initialIssue}: {
  initialIssue?:ReadIssue;
  node:TraceNode; sources:Set<number>; onPage:(index:number)=>void;
}) {
  const {t} = useI18n();
  const [filter,setFilter] = useState<"gaps"|ReadIssue|null>(initialIssue??null);
  const pages = node.first_read_pages;
  if (!pages?.length) return null;
  const gaps = pages.filter(row=>!row.dual);
  const issues = pages.filter(row=>row.failed.length || row.empty.length || !row.readings.length);
  const showGaps = gaps.length>0 && gaps.length<pages.length;
  const groups = {
    affected:issues, failed:issues.filter(p=>p.failed.length), empty:issues.filter(p=>p.empty.length),
    unread:issues.filter(p=>!p.readings.length),
  };
  const counts = {affected:issues.length,failed:groups.failed.length,empty:groups.empty.length,unread:groups.unread.length};
  const byIssue: Partial<Record<ReadIssue,typeof pages>> = {...groups};
  const totals: Partial<Record<ReadIssue,number>> = {...counts};
  for(const reason of readFailures) {
    const matches = groups.failed.filter(row=>row.failed.some(id=>row.failure_reasons?.[id]===reason));
    if(matches.length) {
      byIssue[reason] = matches;
      totals[reason] = matches.length;
    }
  }
  const visible = filter==="gaps" ? gaps : filter ? byIssue[filter] ?? [] : pages;
  const routes = new Map(node.page_routes?.map(route=>[route.page_index,route]));
  const name = (id:string) => id==="PDF_TEXT" ? t("ocr.layer") : engines[id] ?? ocrLabel(id);
  return <section className="first-pages" aria-label={t("firstRead.title")}>
    <header>
      <strong>{t("firstRead.dual",{n:pages.length-gaps.length,total:pages.length})}</strong>
      {showGaps &&
        <button type="button" aria-pressed={filter==="gaps"} onClick={()=>setFilter(filter==="gaps"?null:"gaps")}>
          {filter==="gaps"?t("ade.all"):t("firstRead.gaps",{n:gaps.length})}
        </button>}
    </header>
    {(issues.length>0 || filter && filter!=="gaps") && <ReadIssueFilters
      counts={totals} selected={filter==="gaps"?null:filter} select={setFilter}/>}
    {!visible.length && <p role="status">{t("readFilter.missing")}</p>}
    <p className="meta">{t("firstRead.help")}</p>
    {issues.length>0 && <p className="read-problem">{t("firstRead.issueHelp")}</p>}
    <div className="first-page-list">
      {visible.map(row=>{
        const index=row.page_index;
        const route=routes.get(index);
        const readers=row.readings.filter(id=>id!=="PDF_TEXT");
        const unspecified = row.failed.filter(id=>!readFailures.some(reason=>row.failure_reasons?.[id]===reason));
        const reason = row.dual ? "dualPage" : readers.length>=2 ? "unconfirmed" :
          readers.length===1 ? "single" : route?.strategy==="native" && !row.failed.length && !row.empty.length && row.readings.includes("PDF_TEXT")
            ? "nativeOnly" : row.readings.length ? "noRaster" : "none";
        return <div key={index} className="first-page" data-dual={row.dual}>
          <button type="button" className="link" disabled={!sources.has(index)} onClick={()=>onPage(index)}>
            {t("workbench.page",{n:index+1})} ↗
          </button>
          <div>
            <strong>{t(`firstRead.${reason}`)}</strong>
            {row.readings.length>0 && <small>{row.readings.map(name).join(" · ")}</small>}
            {route?.layer_truncated && <small className="read-problem">{t("ocr.layer.truncated")}</small>}
            {route?.hidden_text && route.layer==="untrusted" && !row.readings.includes("PDF_TEXT") &&
              <small className="read-problem">{t("firstRead.hiddenText")}</small>}
            {unspecified.length>0 && <small className="read-problem">{t("firstRead.failed",{names:unspecified.map(name).join(", ")})}</small>}
            {readFailures.map(reason=>{
              const failed = row.failed.filter(id=>row.failure_reasons?.[id]===reason);
              return failed.length>0 && <div className="first-failure" key={reason}>
                <b>{t(`readCause.${reason}`)} · {failed.map(name).join(", ")}</b>
                <span>{t(`readAdvice.${reason}`)}</span>
              </div>;
            })}
            {row.empty.length>0 && <small className="read-problem">{t("firstRead.empty",{names:row.empty.map(name).join(", ")})}</small>}
            {!sources.has(index) && <small>{t("firstRead.noImage")}</small>}
          </div>
        </div>;
      })}
    </div>
  </section>;
}
