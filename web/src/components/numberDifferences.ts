import type {JobResult,Reading} from "../api/types";
import {printedNumbers} from "./printedNumbers";

export type NumberPosition={line:Reading; offset:number; value:string};
type Occurrence={positions:NumberPosition[]};
export type NumberDifference={
  page:number; value:string; sources:{engine:string; hit?:Occurrence}[];
};

export function pageNumbers(doc:JobResult["document"],page:string){
  const visible=new Set(doc.pages.filter(p=>p.render_artifact_id && (page==="" || p.page_index===Number(page))).map(p=>p.page_index));
  const groups=new Map<number,Map<string,Map<string,Occurrence>>>();
  const seen=new Set<string>();
  for(const c of doc.candidates??[]){
    if(!visible.has(c.page_index)||c.granularity!=="line"||!c.text.trim()||seen.has(c.candidate_id))continue;
    seen.add(c.candidate_id);
    let engines=groups.get(c.page_index);
    if(!engines){engines=new Map();groups.set(c.page_index,engines);}
    let values=engines.get(c.engine_id);
    if(!values){values=new Map();engines.set(c.engine_id,values);}
    for(const {value,key,offset} of printedNumbers(c.text)){
      const prior=values.get(key);
      const position={line:c,offset,value};
      if(prior)prior.positions.push(position);
      else values.set(key,{positions:[position]});
    }
  }
  const differences:NumberDifference[]=[];
  let pages=0;
  for(const [index,engines] of [...groups].sort(([a],[b])=>a-b)){
    if(engines.size<2)continue;
    pages++;
    const tokens=new Set([...engines.values()].flatMap(values=>Array.from(values.keys())));
    for(const key of tokens){
      const sources=Array.from(engines,([engine,values])=>({engine,hit:values.get(key)}));
      const first=sources.find(s=>s.hit)?.hit?.positions[0];
      if(first&&new Set(sources.map(s=>s.hit?.positions.length??0)).size>1)
        differences.push({page:index,value:first.value,sources});
    }
  }
  return {pages,differences};
}
