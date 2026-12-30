import type {GrossComparison} from "../api/types";
import {useI18n} from "../i18n";

// Retain original separators and line breaks. Highlight uncertainty, never insert a replacement.
export function digitMarks(text:string, others:string[]) {
  const rows=others.map(row=>row.replace(/[^0-9]/g,""));
  const width=text.replace(/[^0-9]/g,"").length;
  const shifted=rows.some(row=>row.length!==width);
  let column=0;
  return Array.from(text,ch=>{
    if(!/[0-9]/.test(ch))return {ch,kind:ch==="\n"?"wrap":"mark"};
    const pos=column++;
    return {ch,kind:shifted||rows.some(row=>row[pos]!==ch)?"different":"same"};
  });
}

// Compare only observed characters. With an insertion or omission, mark the
// interval between the common prefix and suffix instead of shifting every glyph.
export function capitalMarks(text:string, readings:string[]) {
  const compact=(value:string)=>Array.from(value.replace(/\s/g,""));
  const source=compact(text);
  const mismatches=new Set<number>();
  for(const value of readings) {
    const peer=compact(value);
    if(source.length===peer.length){
      source.forEach((ch,i)=>{if(ch!==peer[i])mismatches.add(i);});
      continue;
    }
    const limit=Math.min(source.length,peer.length);
    let left=0,right=0;
    while(left<limit && source[left]===peer[left])left++;
    while(right<limit-left && source.at(-right-1)===peer.at(-right-1))right++;
    for(let i=left;i<source.length-right;i++)mismatches.add(i);
  }
  let column=0;
  return Array.from(text,ch=>({ch,different:!(/\s/.test(ch)) && mismatches.has(column++)}));
}

export function GrossReadings({comparison,locate}:{comparison:GrossComparison;locate:(regional:boolean)=>void}) {
  const {t}=useI18n();
  const words=comparison.readings.map(r=>r.words);
  const differentWords=new Set(words.map(s=>s.replace(/\s/g,""))).size>1;
  const originals=comparison.readings.filter(v=>!v.prefix_missing).map(v=>v.digits);
  return <section className="gross-readings" aria-label={t("gross.heading")} data-result={comparison.status}>
    <header><strong>{t("gross.heading")}</strong><b>{t(`gross.${comparison.status}`)}</b></header>
    {differentWords && <small className="gross-flags">{t("gross.diff")}</small>}
    {comparison.readings.map(row=>
      <button key={row.engine+String(!!row.regional)} type="button" onClick={()=>locate(!!row.regional)}>
        <span>{row.engine==="E09"?"Tesseract":"PP-OCRv5 Mobile"} · {row.regional?t("review.cropLine",{n:comparison.crop_line}):t("gross.page")}</span>
        <bdi><em data-warning={row.marker_unclear}>{row.symbol}</em>
          {digitMarks(row.digits,originals).map(({ch,kind},i)=>
            <em key={i} data-kind={kind}>{kind==="wrap"?"↵":ch}</em>)}
        </bdi>
        <small className="gross-words">{capitalMarks(row.words,words).map(({ch,different},i)=>
          different ? <mark key={i}>{ch}</mark> : ch)}</small>
        {(row.tax_boundary || row.extra_bracket || row.damaged_label || row.ambiguous || row.marker_unclear || row.words_unreadable || row.words_conflict || row.section_unclear) && <small className="gross-flags">
          {[row.tax_boundary && t(`gross.${row.tax_boundary}`),
            row.extra_bracket && t("gross.bracket",{raw:row.extra_bracket}),
            row.damaged_label && t("gross.label",{label:row.damaged_label}),row.prefix_missing && t("gross.prefix"),row.section_unclear && t("gross.section"),row.ambiguous && t("gross.separator"),row.marker_unclear && t("gross.marker"),row.words_unreadable && t("gross.words"),row.words_conflict && t("gross.conflict")].filter(Boolean).join(" · ")}
        </small>}
      </button>)}
    <p>{t("gross.help")}</p>
  </section>;
}
