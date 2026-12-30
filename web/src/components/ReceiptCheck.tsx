import type {Field} from "../api/types";
import {useI18n} from "../i18n";

const receiptColumns = ["name","quantity","unit_price","amount"] as const;
const receiptAmounts = ["subtotal","tax_rate","tax_amount","total"] as const;

export function ReceiptCheck({fields:all,select,selected,prefix=""}:{
  fields:Field[]; prefix?:string; select:(f:Field)=>void; selected:string|null;
}) {
  const {t}=useI18n();
  const fields=all.filter(f=>f.path.startsWith(prefix));
  const by = new Map(fields.map(f=>[f.path.slice(prefix.length),f]));
  const net=by.get("amount_ex_tax");
  const alerts=["INVOICE_NET_MISMATCH","INVOICE_ROWS_INCOMPLETE"] as const;
  const reason=alerts.find(r=>net?.reasons.includes(r));
  const statuses=["DERIVATION_WITHHELD","DERIVATION_INVALIDATED"] as const;
  const status=statuses.find(code=>fields.some(f=>f.reasons.includes(code)));
  const invoice=!!reason || net?.derivation?.kind==="sum" || (!!net && !!status);
  if (!invoice && (by.get("subtotal")?.role!=="net" || by.get("total")?.role!=="gross")) return null;
  const columns=invoice ? ["name","quantity","amount"] as const : receiptColumns;
  const amounts=invoice ? ["amount_ex_tax","tax_amount","total"] as const : receiptAmounts;
  const rows = [...new Set(fields.flatMap(f=>f.path.startsWith(prefix+"line_items[") && f.item ? [f.item.index]:[]))].sort((a,b)=>a-b);
  const held = fields.filter(f=>f.reasons.some(r=>invoice?alerts.some(code=>code===r):r==="RECEIPT_HOLD") && !f.review);
  const total=by.get("total");
  const unknownCurrency=total?.reasons.includes("RECEIPT_CURRENCY_UNVERIFIED");
  const missingInput=total?.reasons.includes("RECEIPT_INPUT_MISSING") && !total.review;
  const value = (path:string) => {
    const f=by.get(path);
    if(!f) return "—";
    const alert=held.includes(f);
    const reading=(f.review?f.normalized:f.raw)??"—";
    const decision=f.review && t(({accept:"disposition.confirmed",correct:"disposition.corrected",reject:"disposition.rejected"} as const)[f.review.decision]);
    return <button type="button" data-alert={alert} aria-pressed={selected===f.path}
      aria-label={[path,reading,decision].filter(Boolean).join(" · ")} onClick={()=>select(f)}>
        {alert && <span aria-hidden="true">! </span>}{reading}
        {decision && <small className="receipt-decision">{decision}</small>}
      </button>;
  };
  return <details className="receipt-check" open={!invoice || held.length>0 || !!status}>
    <summary>{t(invoice?"invoice.check":"receipt.check")} · {t("receipt.rows",{n:rows.length})}
      {held.length>0 && <span>{t("receipt.held",{n:held.length})}</span>}</summary>
    {status && <p><strong>{t(`reviewReason.${status}`)}</strong></p>}
    {reason && held.length>0 && <p><strong>{t(`reviewReason.${reason}`)}</strong></p>}
    {unknownCurrency && <p><strong>{t("reviewReason.RECEIPT_CURRENCY_UNVERIFIED")}</strong></p>}
    {missingInput && <p>{t("receipt.missingInput")}</p>}
    {rows.length>0 && <div className="receipt-items">
      <table><thead><tr>{columns.map(k=><th scope="col" key={k}>{t(`receipt.${k}`)}</th>)}</tr></thead>
        <tbody>{rows.map(i=><tr key={i}>{columns.map(k=><td key={k}>{value(`line_items[${i}].${k}`)}</td>)}</tr>)}</tbody>
      </table>
    </div>}
    <table><thead><tr><th scope="col">{t("receipt.item")}</th><th scope="col">{t("receipt.printed")}</th>
      <th scope="col">{t("receipt.computed")}</th></tr></thead>
      <tbody>{amounts.map(k=><tr key={k}><th scope="row">{t(`receipt.${k}`)}</th><td>{value(k)}</td>
        <td className="num">{by.get(k)?.derivation?.computed??"—"}</td></tr>)}</tbody>
    </table>
    <p>{t(invoice?"invoice.help":"receipt.help")}</p>
  </details>;
}
