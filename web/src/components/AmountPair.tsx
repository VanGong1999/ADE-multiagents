import type {AmountPair as Pair, EvidenceReceipt} from "../api/types";
import {useI18n} from "../i18n";
import {Icon} from "./Icon";

export function PrintedFigures({digits}:{digits:string}){
  const [head,tail,...rest]=digits.split("\n");
  if(!head || !tail || rest.length)return <bdi>{digits}</bdi>;
  return <bdi className="figure-fragments" dir="ltr">
    <span>{head}</span><span aria-hidden="true">↵</span><span>{tail}</span>
  </bdi>;
}

export function verifiedSelection(r:EvidenceReceipt, ids:[string,string], revision:number) {
  const pair=r.amount_pair;
  const [start,end]=r.hits;
  if(!pair || !start || !end || r.hits.length!==2 || r.revision!==revision || !r.coverage?.complete ||
    ids[0]===ids[1] || pair.atoms.length!==2 || !pair.engines.length ||
    !pair.atoms.every((atom,i)=>atom===ids[i] && atom===r.hits[i]?.atom_id && r.hits[i]?.polygon?.length) ||
    start.page_index!==end.page_index || start.split_check?.status!=="match" || !start.split_check.selectable ||
    start.split_check.next_atom!==ids[1] || pair.value!==start.split_check.computed ||
    pair.words!==start.split_check.words || pair.head!==start.split_check.head || pair.tail!==start.split_check.tail ||
    !start.text.trimEnd().endsWith(pair.head) || !end.text.trimStart().startsWith(pair.tail))return null;
  if(pair.verification==="native" && (pair.engines.length!==1 || pair.engines[0]!=="PDF_TEXT"))return null;
  if(pair.verification==="cross_checked"){
    const band=start.price_band;
    const digits=(pair.head.slice(1)+"\n"+pair.tail).replaceAll("．",".");
    if(pair.engines.join(",")!=="E09,E10" || band?.engine!=="E10" || band.status!=="match" ||
      band.digit_layout!=="wrapped" || band.digits.replaceAll("．",".")!==digits ||
      band.computed!==pair.value || band.comparison_rows?.status!=="same_digits" ||
      band.comparison_rows.atom_id!==ids[1] ||
      band.comparison_rows.readings.some(row=>row.digits.replaceAll("．",".")!==digits || row.marker_unclear ||
        row.ambiguous || row.words_conflict || row.words_unreadable || row.tax_boundary || row.extra_bracket || row.damaged_label || row.section_unclear || row.prefix_missing) ||
      band.comparison_rows.readings.map(r=>r.engine+(r.regional?"-crop":"")).join(",")!=="E09,E10,E10-crop")return null;
  }
  return pair;
}

type Props={
  pair:Pair;
  active:number;
  locate:(index:number)=>void;
  reset?:()=>void;
  disabled?:boolean;
};

export function AmountPair({pair,active,locate,reset,disabled}:Props){
  const {t}=useI18n();
  const names:Record<string,string>={PDF_TEXT:t("ocr.layer"),E09:"Tesseract",E10:"PP-OCRv5 Mobile"};
  return <section className="cny-check joint-amount" data-result="match" aria-label={t("review.joint")}>
    <header><strong>{t(reset?"review.joint":"review.approvedPair")}</strong>
      <b>{pair.engines.map(id=>names[id]??id).join(" · ")}</b>
    </header>
    {pair.verification && <p className="pair-verification">
      {t(pair.verification==="native"?"review.nativePair":"review.scannedPair")}
    </p>}
    <div>
      {[pair.head,pair.tail].map((text,index)=><button type="button" key={index}
        aria-pressed={index===active} onClick={()=>locate(index)}>
        <span>{t(index?"review.tailRow":"review.headRow")}<Icon name="expand" size={12}/></span>
        <strong><bdi>{text}</bdi></strong>
      </button>)}
    </div>
    <button className="joint-words" type="button" onClick={()=>locate(2)} aria-pressed={active===2}>
      <span>{t("written.words")}<Icon name="expand" size={12}/></span>
      {pair.words}
    </button>
    <footer><span>{t(reset?"review.jointTotal":"workbench.value")}</span><strong>¥ {pair.value}</strong></footer>
    {reset && <>
      <p>{t("review.jointNotice")}</p>
      <button type="button" className="link" disabled={disabled} onClick={reset}>{t("review.undoPair")}</button>
    </>}
  </section>;
}
