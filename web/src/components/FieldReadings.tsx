import {useState} from "react";
import type {Atom,Field,JobResult,Reading} from "../api/types";
import {useI18n} from "../i18n";
import {ReadingArticle} from "./LineReadings";
import {sourceLocations} from "./SourceLines";
import type {ReadingRow} from "./readingRows";

type Identity=Pick<JobResult,"document_id"|"revision">;

// The original line may contain several values. Neither a difference nor agreement
// on this line proves a claim about a particular span.
export function citedReadings(field:Field, atoms:ReadonlyMap<string,Atom>, identity:Identity, rows:ReadingRow[]){
  const byLine=new Map(rows.map(row=>[row.atom,row]));
  const visible=new Set<ReadingRow>();
  for(const {ev} of sourceLocations(field,atoms,identity)){
    const atom=atoms.get(ev.atom_id);
    const id=atom?.kind==="word"?atom.parent_id:atom?.atom_id;
    const row=id && byLine.get(id);
    if(row && row.page===ev.page_index && new Set(row.readings.map(r=>r.engine_id)).size>1)visible.add(row);
  }
  return [...visible];
}

export function FieldReadings({field,atoms,identity,rows,active,locate}:{
  field:Field;atoms:ReadonlyMap<string,Atom>;identity:Identity;rows:ReadingRow[];
  active:string|null;locate:(atom:string|null,c:Reading)=>void
}){
  const {t}=useI18n();
  const [selected,setSelected]=useState("");
  const [cursor,setCursor]=useState<{anchor:string|null;index:number}>();
  const sources=citedReadings(field,atoms,identity,rows);
  const current=active && atoms.get(active);
  const index=cursor?.anchor===active && cursor.index<sources.length ? cursor.index :
    Math.max(0,sources.findIndex(r=>r.atom===active || current && current.parent_id===r.atom));
  const row=sources[index];
  if(!row)return null;
  const step=(n:number)=>{
    setCursor({anchor:active,index:index+n});
    setSelected("");
  };
  return <section className="line-readings field-readings" aria-label={t("checks.readings")}>
    <header><strong>{t("checks.readings")}</strong><span>{index+1} / {sources.length}</span></header>
    <ReadingArticle row={row} selected={selected} setSelected={key=>{setCursor(undefined);setSelected(key);}} locate={locate}/>
    <p>{t("checks.inspect")}</p>
    {sources.length>1 && <footer>
      <button type="button" disabled={!index} onClick={()=>step(-1)}>{t("read.prev")}</button>
      <button type="button" disabled={index+1===sources.length} onClick={()=>step(1)}>{t("read.next")}</button>
    </footer>}
  </section>;
}
