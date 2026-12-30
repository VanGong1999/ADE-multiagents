import {useEngineNames} from "./engineNames";
import {SpanningReading} from "./SpanningReading";
import type {SourceTarget} from "./sourceConflict";
import {PageNumbers} from "./PageNumbers";
import {Fragment,useState} from "react";
import type {JobResult, Reading} from "../api/types";
import {useI18n} from "../i18n";
import {canLocate, comparisonKinds, type ReadingRow, type ComparisonKind} from "./readingRows";
import {differingPart} from "./SourceLines";

const filters=[...comparisonKinds,"all"] as const;
const limit=6;

export function LineReadings({doc,locate,rows,focus,lines,review}:{
  lines?:Map<string,SourceTarget>;review?:(target:SourceTarget)=>void;rows:ReadingRow[];focus?:{page:number;kind:ComparisonKind};doc:JobResult["document"]; locate:(atom:string|null,c:Reading)=>void}) {
  const {t}=useI18n();
  const [filter,setFilter]=useState<ComparisonKind|"all"|null>(focus?.kind??null);
  const [query,setQuery]=useState("");
  const [page,setPage]=useState(focus ? String(focus.page) : "");
  const [offset,setOffset]=useState(0);
  const [selected,setSelected]=useState("");
  const engines=useEngineNames();
  if(!rows.length && !doc.candidates?.some(c=>c.granularity==="line" && c.text.trim()))return null;
  const term=query.trim().normalize("NFC").toLowerCase();
  const matches=rows.filter(r=>(!page || Number(page)===r.page) && (!term||r.search.includes(term)));
  const counts={all:matches.length,numbers:0,different:0,segments:0,single:0,equal:0};
  for(const r of matches)counts[r.kind]++;
  const active=filter??filters.find(k=>counts[k])??"all";
  const visible=active==="all"?matches:matches.filter(r=>r.kind===active);
  const start=offset<visible.length?offset:0;
  return <section className="line-readings" aria-label={t("read.title")}>
    <header><strong>{t("read.title")}</strong><span>{t("read.count",{n:rows.length})}</span></header>
    <div className="reading-search">
      <input type="search" value={query} placeholder={t("read.search")} aria-label={t("read.search")}
        onChange={e=>{setQuery(e.target.value);setOffset(0);setFilter("all");}}/>
      <select value={page} aria-label={t("read.pages")} onChange={e=>{setPage(e.target.value);setOffset(0);setFilter(null);}}>
        <option value="">{t("read.pages")}</option>
        {doc.pages.map(p=><option key={p.page_index} value={p.page_index}>{t("workbench.page",{n:p.page_index+1})}</option>)}
      </select>
    </div>
    <PageNumbers key={page} doc={doc} page={page} engines={engines} rows={rows} locate={locate}/>
    <div className="reading-filters">{filters.map(k=>counts[k]||k==="all"?
      <button type="button" key={k} data-kind={k} aria-pressed={active===k}
        onClick={()=>{setFilter(k);setOffset(0);}}>{t(`read.${k}`)} <b>{counts[k]}</b></button>:null)}</div>
    <p>{t("read.help")}</p>
    {!visible.length && <p role="status">{t("workbench.noMatch")}</p>}
    {visible.slice(start,start+limit).map(row=><ReadingArticle key={row.atom} row={row} locate={locate}
      review={review && lines?.has(row.atom) ? ()=>review(lines.get(row.atom)!) : undefined} selected={selected} setSelected={setSelected}/>)}
    {visible.length>limit && <footer>
      <button type="button" disabled={!start} onClick={()=>setOffset(start-limit)}>{t("read.prev")}</button>
      <span>{start+1}–{Math.min(start+limit,visible.length)} / {visible.length}</span>
      <button type="button" disabled={start+limit>=visible.length} onClick={()=>setOffset(start+limit)}>{t("read.next")}</button>
    </footer>}
  </section>;
}

export function ReadingArticle({row,selected,setSelected,locate,review}:{
  review?:()=>void;
  row:ReadingRow;selected:string;setSelected:(key:string)=>void;locate:(atom:string|null,c:Reading)=>void
}){
  const {t}=useI18n();
  const engines=useEngineNames();
  const parts=["numbers","different"].includes(row.kind)?differingPart(row.comparable.map(c=>c.text)):null;
  return <article className={review?"linked-reading":undefined} key={row.atom} data-kind={row.kind}>
    <header><span>{t("workbench.page",{n:row.page+1})}{row.order>=0 && " · "+t("read.line",{n:row.order+1})}</span>
      <strong>{t(`read.${row.kind}`)}</strong>
    </header>
    {row.readings.map(c=>{
      const part=parts?.[row.comparable.indexOf(c)];
      const cell=row.spanning.has(c.candidate_id) && row.comparable.length===1 ? row.comparable[0] : undefined;
      const key=JSON.stringify([row.atom,c.candidate_id]);
      const enabled=canLocate(row,c);
      const words=row.words?.get(c.candidate_id);
      return <Fragment key={c.candidate_id}><button type="button" disabled={!enabled}
        data-selected={selected===key} onClick={()=>{setSelected(key);locate(row.spanning.has(c.candidate_id)?null:row.atom,c);}}>
        <span>{engines[c.engine_id]??c.engine_id}
          <small>{row.spanning.has(c.candidate_id)?t("read.spanning"):enabled?t(`read.${c.localization}`):t("read.unavailable")}</small></span>
        <bdi>{part?<>{part.before}<mark>{part.change}</mark>{part.after}</>:
          cell && cell.engine_id!==c.engine_id ? <SpanningReading row={c.text} cell={cell.text}/> : c.text}</bdi>
      </button>
      {words && <WordBoxes words={words} row={row} engine={engines[c.engine_id]??c.engine_id}
        selected={selected} select={(word,id)=>{setSelected(id);locate(row.atom,word);}}/>}
      </Fragment>;
    })}
    {review && <button type="button" className="review-line-link" onClick={review}>{t("sourceQueue.reviewLine")} ↗</button>}
  </article>;
}

const wordLimit=16;

function WordBoxes({words,row,engine,selected,select}:{
  words:Reading[]; row:ReadingRow; engine:string; selected:string; select:(word:Reading,id:string)=>void;
}){
  const {t}=useI18n();
  const [start,setStart]=useState(0);
  const [open,setOpen]=useState(false);
  const from=start<words.length?start:0;
  return <details className="word-boxes" onToggle={e=>setOpen(e.currentTarget.open)}>
    <summary>{t("read.words",{engine,n:words.length})}</summary>
    {open && <>
      <div>{words.slice(from,from+wordLimit).map((word,i)=>{
        const score=word.native_scores?.find(s=>s.engine_id===word.engine_id && s.name==="tesseract_word_conf" &&
          s.scale==="tesseract_conf_0_100" && Number.isFinite(s.value) && s.value>=0 && s.value<=100);
        const id=JSON.stringify([row.atom,word.candidate_id]);
        const enabled=canLocate(row,word);
        return <button type="button" key={word.candidate_id} disabled={!enabled} aria-pressed={selected===id}
          title={enabled?t("read.wordLocate"):t("read.unavailable")} onClick={()=>select(word,id)}>
          <small>{from+i+1}</small><bdi>{word.text}</bdi>
          {score && <small className="word-score">{t("read.raw",{n:score.value})}</small>}
        </button>;
      })}</div>
      {words.length>wordLimit && <footer>
        <button type="button" disabled={!from} onClick={()=>setStart(from-wordLimit)}>{t("read.prev")}</button>
        <span>{from+1}–{Math.min(from+wordLimit,words.length)} / {words.length}</span>
        <button type="button" disabled={from+wordLimit>=words.length} onClick={()=>setStart(from+wordLimit)}>{t("read.next")}</button>
      </footer>}
      <small>{t("read.wordHint")}</small>
    </>}
  </details>;
}
