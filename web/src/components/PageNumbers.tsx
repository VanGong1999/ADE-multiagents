import {useMemo,useState} from "react";
import type {JobResult,Reading} from "../api/types";
import {useI18n} from "../i18n";
import {canLocate,type ReadingRow} from "./readingRows";
import {pageNumbers,type NumberPosition} from "./numberDifferences";

function NumberSource({value,engine,positions,targets,locate}:{
  value:string;engine:string;positions:NumberPosition[];targets:Map<string,ReadingRow>;
  locate:(atom:string|null,c:Reading)=>void;
}){
  const {t}=useI18n();
  const [index,setIndex]=useState(0);
  const current=index<positions.length?index:0;
  const hit=positions[current];
  const target=hit&&targets.get(hit.line.candidate_id);
  const move=(next:number)=>{
    const entry=positions[next];
    if(!entry)return;
    setIndex(next);
    const row=targets.get(entry.line.candidate_id);
    if(row)locate(row.spanning.has(entry.line.candidate_id)?null:row.atom,entry.line);
  };
  return <div className="number-source">
    <button type="button" disabled={!target}
      onClick={()=>move(current)}>
      <span>{engine}<small>{t("read.times",{n:positions.length})}</small></span>
      {hit?<bdi>{hit.offset>32?"…":""}{hit.line.text.slice(Math.max(0,hit.offset-32),hit.offset)}
        <mark>{hit.value}</mark>{hit.line.text.slice(hit.offset+hit.value.length,hit.offset+hit.value.length+32)}
        {hit.line.text.length>hit.offset+hit.value.length+32?"…":""}
        {target?.spanning.has(hit.line.candidate_id)&&<small>{t("read.spanning")}</small>}
        {!target&&<small>{t("read.unavailable")}</small>}</bdi>:<small>{t("read.notSeen")}</small>}
    </button>
    {positions.length>1&&<div className="number-move" role="group" aria-label={engine+" · "+value}>
      <button type="button" disabled={!current} onClick={()=>move(current-1)}>{t("read.previousHit")}</button>
      <span role="status">{current+1} / {positions.length}</span>
      <button type="button" disabled={current===positions.length-1} onClick={()=>move(current+1)}>{t("read.nextHit")}</button>
    </div>}
  </div>;
}

export function PageNumbers({doc,page,engines,rows,locate}:{
  doc:JobResult["document"];page:string;engines:Record<string,string>;rows:ReadingRow[];
  locate:(atom:string|null,c:Reading)=>void;
}){
  const {t}=useI18n();
  const {pages,differences}=useMemo(()=>pageNumbers(doc,page),[doc,page]);
  const targets=useMemo(()=>{
    const byId=new Map<string,ReadingRow>();
    for(const row of rows)for(const c of row.readings)
      if(canLocate(row,c))byId.set(c.candidate_id,row);
    return byId;
  },[rows]);
  const changedLines=rows.filter(row=>row.kind==="numbers"&&row.source&&
    (page===""||row.page===Number(page))).length;
  const [offset,setOffset]=useState(0);
  if(!pages)return null;
  const start=offset<differences.length?offset:0;
  const size=4;
  return <details className="page-numbers">
    <summary>{t("read.pageNumbers",{pages,n:differences.length})}
      {changedLines>0&&<span> · {t("read.changedLines",{n:changedLines})}</span>}
    </summary>
    <p>{t("read.numberHelp")}</p>
    {differences.slice(start,start+size).map(({page:index,value,sources})=>
      <article key={index+"-"+value} data-kind="numbers">
        <header><strong><bdi>{value}</bdi></strong>{t("workbench.page",{n:index+1})}</header>
        {sources.map(({engine,hit})=>
          <NumberSource key={engine} value={value} engine={engines[engine]??engine}
            positions={hit?.positions??[]} targets={targets} locate={locate}/>)}
      </article>)}
    {differences.length>size&&<footer>
      <button type="button" disabled={!start} onClick={()=>setOffset(start-size)}>{t("read.prev")}</button>
      <span>{start+1}–{Math.min(start+size,differences.length)} / {differences.length}</span>
      <button type="button" disabled={start+size>=differences.length} onClick={()=>setOffset(start+size)}>{t("read.next")}</button>
    </footer>}
  </details>;
}
