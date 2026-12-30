import {WrittenLiteral, writtenResult} from "./WrittenLiteral";
import {AmountPair} from "./AmountPair";
import type { Atom, Evidence, Field } from "../api/types";
import { useI18n } from "../i18n";

type Span = [number, number];

// Server offsets count Unicode code points. Never locate a repeated value by string search.
export function excerpt(text: string, line: Span, hit: Span, raw: string) {
  if (!raw || text.length > 16384 || ![...line, ...hit].every(Number.isSafeInteger)) return null;
  const chars = Array.from(text);
  const start = hit[0] - line[0], end = hit[1] - line[0];
  if (line[0] < 0 || line[1] - line[0] !== chars.length || start < 0 || end > chars.length ||
      start >= end || end - start > 180 || chars.slice(start, end).join("") !== raw) return null;
  return {
    left: (start > 42 ? "…" : "") + chars.slice(Math.max(0, start - 42), start).join(""),
    right: chars.slice(end, end + 32).join("") + (end + 32 < chars.length ? "…" : ""),
  };
}

// Compute only the differing window. Retain all OCR characters and use no new evidence offsets.
export function differingPart(values: string[]) {
  if(values.length<2 || values.some(v=>!v||v.length>180))return null;
  const source=values.map(v=>Array.from(v));
  const first=source[0];
  if(!first)return null;
  const shortest=source.reduce((n,v)=>Math.min(n,v.length),180);
  let start=0, tail=0;
  while(start<shortest&&source.every(v=>v[start]===first[start]))start++;
  if(source.every(v=>v.length===start))return null;
  while(tail<shortest-start&&source.every(v=>v[v.length-1-tail]===first[first.length-1-tail]))tail++;
  return source.map(v=>({
    before:v.slice(0,start).join(""),
    change:v.slice(start,v.length-tail).join(""),
    after:v.slice(v.length-tail).join(""),
  }));
}

type SourceIdentity = {document_id:string; revision:number};

function verifiedLine(raw:string | null | undefined, ev: Evidence | undefined,
  atoms:ReadonlyMap<string, Atom>, identity:SourceIdentity) {
  if (!raw || !ev?.text_span || ev.document_id!==identity.document_id || ev.revision!==identity.revision) return null;
  const atom = atoms.get(ev.atom_id);
  if (!atom?.text_span || atom.page_index!==ev.page_index || ev.text_span[0]<atom.text_span[0] ||
      ev.text_span[1]>atom.text_span[1]) return null;
  const line = atom.kind === "word" && atom.parent_id ? atoms.get(atom.parent_id) : atom;
  if (!line?.text || !line.text_span || line.page_index !== ev.page_index || !["line","cell"].includes(line.kind)) return null;
  const snippet = excerpt(line.text, line.text_span, ev.text_span, raw);
  const id = [ev.page_index, ...ev.text_span].join("/");
  return snippet ? {id,ev,raw,...snippet} : null;
}

// A capitalization is a check on one occurrence. It is never a numeric vote.
export function amountComparison(field:Field, atoms:ReadonlyMap<string,Atom>, identity:SourceIdentity) {
  const check=field.cny_check;
  if(!check || check.version!==(check.continuation?2:1) || field.unit!=="CNY" || field.review ||
     field.reasons.includes("REDACTED_BY_ACL"))return null;
  const digits=verifiedLine(field.raw,field.evidence[0],atoms,identity);
  const words=verifiedLine(check.raw,check.citation,atoms,identity);
  if(!digits || !words || digits.ev.page_index!==words.ev.page_index || digits.id===words.id)return null;
  const header=check.header && verifiedLine(check.header.raw,check.header.citation,atoms,identity);
  if(check.header && (!header || header.ev.page_index!==words.ev.page_index ||
    header.ev.text_span![1]>Math.min(digits.ev.text_span![0],words.ev.text_span![0])))return null;
  const tail=check.continuation && verifiedLine(check.continuation.raw,check.continuation.citation,atoms,identity);
  const figuresFirst = field.provenance?.label==="协议费用总额" && field.critical &&
    field.reasons.includes("CNY_WORDS_WRAPPED") && !check.tax_marker &&
    digits.ev.text_span![1]<=words.ev.text_span![0] && tail?.ev.atom_id!==words.ev.atom_id;
  if (check.continuation && (!tail || header || tail.ev.page_index!==words.ev.page_index ||
      words.ev.text_span![1]>tail.ev.text_span![0] ||
      (!figuresFirst && tail.ev.text_span![1]>digits.ev.text_span![0]))) return null;
  if(field.reasons.includes("CNY_TAX_MARKER_SEPARATE")!==Boolean(check.tax_marker))return null;
  const marker=check.tax_marker && verifiedLine(check.tax_marker.raw,check.tax_marker.citation,atoms,identity);
  if(check.tax_marker && (!marker || marker.ev.page_index!==digits.ev.page_index ||
      marker.ev.text_span![0]<digits.ev.text_span![1] || marker.ev.atom_id===digits.ev.atom_id ||
      !/^[（(〈《<〔【]含税[）)〉》>〕】]$/u.test(marker.raw)))return null;
  return {digits,words,check,header,tail,marker};
}

export function sourceLocations(field:Field, atoms:ReadonlyMap<string, Atom>, identity:SourceIdentity) {
  // Corrections and rejections carry a separate review history.
  if (field.review || !field.evidence.length || field.reasons.includes("REDACTED_BY_ACL")) return [];
  const path = field.name?.split(".").pop();
  const cue = path==="contract_no" ? "CONTRACT_NUMBER_PARTY_ONLY" : path==="sign_date" ? "DATE_SIGNATORY_ONLY" : null;
  const candidates = [
    ...field.evidence.map(citation=>({raw:field.raw,citation,atom_id:citation.atom_id,party_only:!!cue && field.reasons.includes(cue)})),
    ...field.alternatives,
  ];
  const seen = new Set<string>();
  return candidates.flatMap(({raw, citation: ev, atom_id, party_only}, index) => {
    if (atom_id!==ev?.atom_id) return [];
    const row=verifiedLine(raw,ev,atoms,identity);
    if (!row || seen.has(row.id)) return [];
    seen.add(row.id);
    const badge: "partyNumber" | "partyDate" | "primaryReading" | null = !cue ? null : party_only===true ? (path==="contract_no" ? "partyNumber" : "partyDate")
      : index===0 && field.alternatives.length ? "primaryReading" : null;
    return [{...row,badge}];
  });
}

export function reviewedGross(field:Field,atoms:ReadonlyMap<string,Atom>,identity:SourceIdentity){
  const selected=field.review?.gross_selection, clause=field.review?.gross_clause;
  const [ev]=field.evidence;
  if(!selected || !clause || !ev || field.evidence.length!==1 || field.review?.decision!=="correct" ||
    field.normalized!==selected.value || field.unit!=="CNY" || field.reasons.includes("REDACTED_BY_ACL") ||
    clause.atom_id===ev.atom_id || selected.atoms[0]!==clause.atom_id || selected.atoms[1]!==ev.atom_id ||
    clause.page_index!==ev.page_index || !verifiedLine(atoms.get(clause.atom_id)?.text,clause,atoms,identity) ||
    !verifiedLine(selected.raw,ev,atoms,identity) || clause.text_span![1]>ev.text_span![0])return null;
  return {selected,clause,ev};
}

export function reviewedPair(field:Field, atoms:ReadonlyMap<string,Atom>, identity:SourceIdentity){
  const pair=field.review?.amount_pair;
  if(!pair || field.review?.decision!=="correct" || field.normalized!==pair.value || field.unit!=="CNY" ||
     field.evidence.length!==2 || field.reasons.includes("REDACTED_BY_ACL"))return null;
  const [a,b]=field.evidence, w=pair.words_citation;
  if(!a || !b || a.atom_id===b.atom_id || w.atom_id!==a.atom_id || a.atom_id!==pair.atoms[0] ||
    b.atom_id!==pair.atoms[1] || a.page_index!==b.page_index ||
    !verifiedLine(pair.head,a,atoms,identity) || !verifiedLine(pair.tail,b,atoms,identity) ||
    !verifiedLine(pair.words,w,atoms,identity) || w.text_span![1]>a.text_span![0] || a.text_span![1]>b.text_span![0])return null;
  return {pair,refs:[a,b,w]};
}

export function SourceLines({field, atoms, onLocate, active, activeSpan, identity, page}: {
  field: Field;
  atoms: ReadonlyMap<string, Atom>;
  active: string | null;
  activeSpan?: Span | null;
  identity: SourceIdentity;
  page: number;
  onLocate: (ev: Evidence) => void;
}) {
  const {t} = useI18n();
  const rows=sourceLocations(field,atoms,identity);
  const conflict=field.reasons.includes("FIELD_CONFLICT");
  const comparison=amountComparison(field,atoms,identity);
  const variant = field.reasons.includes("CNY_VARIANT_WORDS");
  const taxConflict=field.reasons.includes("CNY_TAX_MISMATCH");
  const isActive=(ev:Evidence)=> ev.atom_id===active && ev.page_index===page &&
    !!activeSpan && ev.text_span?.[0]===activeSpan[0] && ev.text_span[1]===activeSpan[1];
  const approved=reviewedGross(field,atoms,identity);
  if(approved)return <section className="cny-check joint-amount" data-result="match">
    <header><strong>{t("gross.gross")}</strong><b>{t("workbench.page",{n:approved.ev.page_index+1})}</b></header>
    <div>
      <button type="button" aria-pressed={isActive(approved.clause)} onClick={()=>onLocate(approved.clause)}>
        {t("gross.clause")}</button>
      <button type="button" aria-pressed={isActive(approved.ev)} onClick={()=>onLocate(approved.ev)}>
        <small>{t("gross.original")}</small><strong>{approved.selected.raw}</strong></button>
    </div>
  </section>;
  const joined=reviewedPair(field,atoms,identity);
  if(joined)return <AmountPair pair={joined.pair} active={joined.refs.findIndex(isActive)}
    locate={index=>onLocate(joined.refs[index]!)}/>;
  if (!rows.length) return null;
  const groups = new Map<string, typeof rows>();
  for(const row of rows){
    const items=groups.get(row.raw);
    if(items)items.push(row);
    else groups.set(row.raw,[row]);
  }
  const sameAtom=rows.filter(r=>r.ev.atom_id===active && r.ev.page_index===page);
  const current=activeSpan ? sameAtom.find(({ev})=>ev.text_span?.[0]===activeSpan[0] && ev.text_span[1]===activeSpan[1])
    : sameAtom.length===1 ? sameAtom[0] : undefined;
  const diff=conflict && ["contract_no","sign_date","amount"].includes(field.name.split(".").pop()??"")
    ? differingPart([...groups.keys()]) : null;
  return <section className="source-lines" data-conflict={conflict}>
    {comparison && <section className="cny-check field-amount" data-result={taxConflict?"mismatch":writtenResult(comparison.check.status,variant)}
      aria-label={t("written.heading")}>
      <header><strong>{t("written.heading")}</strong>
        <b>{t(taxConflict?"review.taxMismatch":`written.${writtenResult(comparison.check.status,variant)}`)}</b>
      </header>
      {comparison.marker && <button type="button" className="price-header tax-marker"
        aria-pressed={isActive(comparison.marker.ev)} onClick={()=>onLocate(comparison.marker!.ev)}>
        <span>{t("written.marker")} · {t("workbench.page",{n:comparison.marker.ev.page_index+1})}</span>
        <bdi>{comparison.marker.raw}</bdi>
      </button>}
      {comparison.header && <button className="price-header" type="button"
        aria-pressed={isActive(comparison.header.ev)} onClick={()=>onLocate(comparison.header!.ev)}>
        <span>{t("written.header")} · {t("workbench.page",{n:comparison.header.ev.page_index+1})}</span>
        <bdi>{comparison.header.raw}</bdi>
      </button>}
      <div>
        {(["digits","words"] as const).map(kind=>{
          const {ev,raw}=comparison[kind];
          return <button key={kind} type="button" onClick={()=>onLocate(ev)} aria-pressed={isActive(ev)}>
            <span>{t(`written.${kind}`)} <small>{t("workbench.page",{n:ev.page_index+1})}</small></span>
            <strong><bdi><WrittenLiteral raw={raw} variant={variant && kind==="words"}/></bdi></strong>
            {kind==="words" && !comparison.tail && comparison.check.computed &&
              <small>{t("written.converted",{value:comparison.check.computed})}</small>}
          </button>;
        })}
      </div>
      {comparison.tail && <button type="button" className="capital-tail"
        aria-pressed={isActive(comparison.tail.ev)} onClick={()=>onLocate(comparison.tail!.ev)}>
        <span>{t("written.tail")} · {t("workbench.page",{n:comparison.tail.ev.page_index+1})}</span>
        <strong><WrittenLiteral raw={comparison.tail.raw} variant={variant}/></strong>
        {comparison.check.computed && <small>{t("written.joined",{value:comparison.check.computed})}</small>}
      </button>}
      {comparison.tail && isActive(comparison.tail.ev) && <section className="paired-line">
        <p>{comparison.tail.left}<mark>{comparison.tail.raw}</mark>{comparison.tail.right}</p>
      </section>}
      {isActive(comparison.words.ev) && <section className="paired-line">
        <p>{comparison.words.left}<mark>{comparison.words.raw}</mark>{comparison.words.right}</p>
      </section>}
      <p>{t("written.guide")}</p>
    </section>}
    <h3>{t(conflict ? "workbench.compareSources" : "workbench.sourceLine")}</h3>
    {rows.length>1 && <div className="source-totals">
      <span>{t("workbench.sourceReadings",{n:groups.size})}</span>
      <span>{t("workbench.sourceLocations",{n:rows.length})}</span>
      <span>{t("workbench.sourcePages",{n:new Set(rows.map(r=>r.ev.page_index)).size})}</span>
    </div>}
    {diff && <p className="field-diff-hint">{t("workbench.diffHint")}</p>}
    {Array.from(groups,([raw,items],index)=>{
      const part=diff?.[index];
      const highlighted=items.find(r=>r===current);
      const row=highlighted ?? items[0]!;
      return <div className="source-reading" key={raw}>
        <button type="button" onClick={()=>onLocate(row.ev)} data-current={!!highlighted}
          aria-current={highlighted && items.length===1 ? "location" : undefined}>
          <span className="num">{t("workbench.page", {n:row.ev.page_index+1})}</span>
          <bdi>{row.badge && <small className="identity-role" data-role={row.badge}>{t(row.badge==="primaryReading" && field.normalized==null ? "identity.anchor" : `workbench.${row.badge}`)}</small>}{row.left}<mark>{part ? <>{part.before}<em className="field-diff">{part.change}</em>{part.after}</> : raw}</mark>{row.right}</bdi>
          {highlighted && <span className="source-position">{t("workbench.currentSource")}</span>}
        </button>
        {items.length>1 && <div className="occurrence-links">
          {items.map(({ev,id},i)=><button type="button" key={id}
            aria-current={id===current?.id?"location":undefined}
            aria-label={t("workbench.jumpOccurrence",{page:ev.page_index+1,n:i+1,value:raw})}
            onClick={()=>onLocate(ev)}>{t("workbench.page",{n:ev.page_index+1})}
            {items.some(o=>o.id!==id&&o.ev.page_index===ev.page_index) ? " · "+(i+1) : ""}</button>)}
        </div>}
      </div>;
    })}
    {groups.size<rows.length && <p className="source-note">{t("workbench.repeatHint")}</p>}
    {conflict && <p>{t("workbench.compareHint")}</p>}
  </section>;
}
