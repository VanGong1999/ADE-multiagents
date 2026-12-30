import type {JobResult, Reading} from "../api/types";
import {printedNumbers} from "./printedNumbers";

export type ComparisonKind = "numbers" | "different" | "single" | "equal" | "segments";
export type ReadingRow = {
  atom:string; page:number; order:number; kind:ComparisonKind;
  words?:Map<string,Reading[]>;
  spanning:Set<string>; comparable:Reading[]; readings:Reading[]; search:string; source:boolean;
};

// Decimal points, negative signs, date separators and leading zeroes must survive comparison.
function numbers(value:string) {
  return JSON.stringify(Array.from(printedNumbers(value),m=>m.key));
}

export function lineReadings(doc:JobResult["document"]):ReadingRow[] {
  const index=new Map((doc.candidates??[]).filter(c=>c.granularity==="line" && c.text.trim())
    .map(c=>[c.candidate_id,c]));
  const words=new Map<string,Reading[]>();
  for(const word of doc.candidates??[]){
    if(word.granularity!=="word" || !word.parent_candidate_id || !word.text.trim()) continue;
    const line=index.get(word.parent_candidate_id);
    if(!line || line.page_index!==word.page_index || line.engine_id!==word.engine_id ||
      !word.attempt_id || line.attempt_id!==word.attempt_id ||
      !word.raw_artifact_id || line.raw_artifact_id!==word.raw_artifact_id) continue;
    const children=words.get(line.candidate_id)??[];
    children.push(word);
    words.set(line.candidate_id,children);
  }
  const seen=new Set<string>(), shared=new Set<string>();
  for(const page of doc.pages)for(const atom of page.atoms){
    if(atom.kind!=="line" || atom.page_index!==page.page_index)continue;
    for(const id of new Set(atom.candidate_ids)){
      if(index.get(id)?.page_index!==page.page_index)continue;
      if(seen.has(id))shared.add(id);
      seen.add(id);
    }
  }
  const result:ReadingRow[]=[];
  for(const page of doc.pages){
    for(const atom of page.atoms){
      if(atom.kind!=="line" || atom.page_index!==page.page_index) continue;
      const readings=[...new Set(atom.candidate_ids)].flatMap(id=>{
        const c=index.get(id);
        return c && c.page_index===page.page_index ? [c] : [];
      });
      if(!readings.length)continue;
      const pieces=new Map<string,number>();
      for(const r of readings)if(!shared.has(r.candidate_id))pieces.set(r.engine_id,(pieces.get(r.engine_id)??0)+1);
      const comparable=readings.filter(c=>!shared.has(c.candidate_id)&&pieces.get(c.engine_id)===1);
      const values=comparable.map(r=>r.text.trim().normalize("NFC").replace(/\s+/gu," "));
      // One engine can contribute several fragments to a region. Never compare
      // those fragments as complete, independently corroborating transcripts.
      const spanning=new Set(readings.map(c=>c.candidate_id).filter(id=>shared.has(id)));
      const kind=new Set(values).size>1 ? (new Set(values.map(numbers)).size>1 ? "numbers" : "different")
        : comparable.length!==readings.length ? "segments" : readings.length===1 ? "single" : "equal";
      const attached=new Map<string,Reading[]>();
      for(const c of readings){
        const children=words.get(c.candidate_id);
        if(children?.length && !spanning.has(c.candidate_id)) attached.set(c.candidate_id,children);
      }
      result.push({...(attached.size?{words:attached}:{}),atom:atom.atom_id,page:page.page_index,order:atom.reading_order??-1,
        source:!!page.render_artifact_id,spanning,comparable,kind,readings,search:readings.map(r=>r.text.normalize("NFC")).join("\n").toLowerCase()});
    }
  }
  return result;
}

export function canLocate(row:ReadingRow, c:Reading){
  return row.source && row.page===c.page_index && c.localization!=="unavailable"
    && !!c.polygon && c.polygon.length>=3 && c.polygon.every(([x,y])=>Number.isFinite(x)&&Number.isFinite(y));
}


export const comparisonKinds = ["numbers","different","segments","single","equal"] as const;
export type PageCounts = Record<ComparisonKind, number>;

export function pageCounts(rows: ReadingRow[]) {
  const result = new Map<number, PageCounts>();
  for (const row of rows) {
    const group = result.get(row.page) ?? {numbers:0, different:0, segments:0, single:0, equal:0};
    group[row.kind]++;
    result.set(row.page, group);
  }
  return result;
}
