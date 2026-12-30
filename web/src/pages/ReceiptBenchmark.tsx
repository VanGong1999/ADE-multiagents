import {useI18n} from "../i18n";
import {receiptPdf,receiptReport,receipts} from "./samplePdf";

export function ReceiptBenchmark(){
  const {t}=useI18n();
  const routes=["auto","off","off250"] as const;
  const label=(mode:typeof routes[number])=>mode==="auto"?t("receipt.native"):`OCR · ${mode==="off"?200:250} DPI`;
  return <section className="panel paired-ocr receipt-study" aria-label={t("receipt.benchmark")}>
    <header><div><h2>{t("receipt.benchmark")}</h2><span className="meta">{t("receipt.split")}</span></div>
      <a download="receipts.json" href={new URL("../../../docs/audit/evidence/phase-39/paired.json",import.meta.url).href}>{t("ocr.download")}</a>
    </header>
    <div className="paired-scroll"><table className="data num"><thead><tr>
      <th>{t("receipt.mode")}</th><th>{t("receipt.accuracy")}</th><th>{t("receipt.exact")}</th>
      <th>{t("receipt.lineRows")}</th><th>{t("receipt.false")}</th><th>{t("receipt.blocked")}</th>
      <th>P50 / P95 (ms)</th>
    </tr></thead><tbody>{routes.map(mode=>{
      const m=receiptReport.summary[mode]!;
      return <tr key={mode}><th scope="row">{label(mode)}</th><td>{m.critical_correct} / {m.critical}</td>
        <td>{m.critical_exact} / {m.attempts}</td><td>{m.matched} / {m.truth_rows}</td>
        <td>{m.false_fills} / {m.absent}</td><td>{m.held_docs} / {m.attempts}</td><td>{m.p50_ms} / {m.p95_ms}</td></tr>;
    })}</tbody></table></div>
    <details><summary>{t("receipt.compare")}</summary>
      <p className="meta">{t("receipt.method")}</p>
      <div className="paired-scroll"><table className="data num"><thead><tr><th>PDF</th><th>{t("receipt.tax_rate")}</th>
        {routes.map(k=><th key={k}>{label(k)}</th>)}</tr></thead><tbody>
        {receipts.map(r=><tr key={r.seed}><th scope="row"><a download href={receiptPdf(r.seed)}>receipt-{r.seed}.pdf</a></th>
          <td>{r.expected_rate??"—"}</td>{routes.map(k=>{
            const record=receiptReport.records.find(x=>x.seed===r.seed&&x.route===k)!;
            return <td key={k} data-wrong={record.rate!==record.expected_rate}>{record.rate??"—"}
              {record.holds.length>0&&" · "+t("receipt.held",{n:record.holds.length})}</td>;
          })}</tr>)}
      </tbody></table></div>
    </details>
  </section>;
}
