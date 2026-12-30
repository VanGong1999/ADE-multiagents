import type {EvidenceReceipt, GrossDraft} from "../api/types";
import {useI18n} from "../i18n";
import {Icon} from "./Icon";

function normalized(raw:string) {
  return /^(?:[1-9][0-9]{0,2}(?:[,，][0-9]{3}){1,3}|[1-9][0-9]{0,11}|0)[.．][0-9]{2}$/.test(raw)
    ? raw.replace(/[,，]/g,"").replace("．",".") : null;
}

// A regional amount alone never authorizes a draft. Verify the fresh receipt
// against the two displayed rows and the value the reviewer actually selected.
export function grossDraft(r:EvidenceReceipt,revision:number,requested?:GrossDraft){
  const leads=r.hits.filter(h=>h.gross_draft);
  const start=leads[0], draft=start?.gross_draft, band=start?.price_band;
  if(leads.length!==1 || !draft || r.revision!==revision || !r.coverage?.complete ||
     draft.atoms.length!==2 || start.atom_id!==draft.atoms[0] || !start.polygon?.length ||
     !band || band.engine!=="E10" || band.status!=="match" || band.role!=="gross" ||
     band.computed!==draft.value || normalized(draft.raw)!==draft.value || draft.value==="0.00" ||
     band.tax_status==="mismatch" || band.corroborated_atom!==draft.atoms[1])return null;
  const end=r.hits.find(h=>h.atom_id===draft.atoms[1]), matrix=band.comparison_rows;
  if(!end || start===end || end.page_index!==start.page_index || !end.polygon?.length ||
     end.text.split(draft.raw).length!==2 || matrix?.status!=="same_digits" || matrix.atom_id!==end.atom_id ||
     matrix.readings.length!==3 || matrix.readings.some((row,i)=>
       row.engine!==(i===0?"E09":"E10") || !!row.regional!==(i===2) || row.tax_boundary || row.extra_bracket || row.damaged_label || row.section_unclear ||
       row.ambiguous || row.marker_unclear || row.words_conflict || (i===2 && row.words_unreadable) ||
       normalized(row.digits)!==draft.value)) return null;
  if(requested){
    const locked=r.gross_selection;
    if(!locked || r.amount_pair || r.hits.length!==2 || r.hits[0]!==start || r.hits[1]!==end ||
       [locked,requested].some(view=>view.raw!==draft.raw || view.value!==draft.value ||
         view.atoms.length!==2 || view.atoms.some((id,i)=>id!==draft.atoms[i])))return null;
  }else if(r.gross_selection)return null;
  return draft;
}

export function GrossDraftCard({draft,receipt,active,locate,choose,reset,disabled}:{
  draft:GrossDraft;receipt:EvidenceReceipt;active:number;locate:(index:number)=>void;
  choose?:()=>void;reset:()=>void;disabled:boolean;
}){
  const {t}=useI18n();
  const a=receipt.hits.findIndex(h=>h.atom_id===draft.atoms[0]);
  const b=receipt.hits.findIndex(h=>h.atom_id===draft.atoms[1]);
  const start=receipt.hits[a],band=start?.price_band;
  if(!start || !band || band.status!=="match")return null;
  return <section className="cny-check joint-amount gross-draft" aria-label={t("gross.checked")} data-result="match">
    <header><strong>{t(receipt.gross_selection?"gross.locked":"gross.checked")}</strong>
      <b>{t("workbench.page",{n:start.page_index+1})}</b></header>
    <div>
      <button type="button" aria-pressed={active===a} onClick={()=>locate(a)}>
        <span>{t("gross.clause")} <Icon name="expand" size={12}/></span>
        <strong>{t("gross.gross")}</strong>
      </button>
      <button type="button" aria-pressed={active===b} onClick={()=>locate(b)}>
        <span>{t("gross.original")} <Icon name="expand" size={12}/></span>
        <strong><bdi>{draft.raw}</bdi></strong>
      </button>
    </div>
    <small>Tesseract + PP-OCRv5 Mobile</small>
    <p>{t("gross.wordCheck")} · <bdi>{band.words}</bdi></p>
    <p>{t("gross.verify")}</p>
    {receipt.gross_selection
      ? <button type="button" className="link" disabled={disabled} onClick={reset}>{t("review.undoPair")}</button>
      : choose && <button type="button" className="join-amount" disabled={disabled} onClick={choose}>{t("gross.choose")}</button>}
  </section>;
}
