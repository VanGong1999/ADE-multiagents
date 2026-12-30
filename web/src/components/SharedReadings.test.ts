import {it,expect} from "vitest";
import type {EvidenceReceipt} from "../api/types";
import {readingRows} from "./SharedReadings";

function sample(){
  return {source_rows:[{row_index:4,members:[{atom_id:"a",column_index:0},{atom_id:"b",column_index:2}]}],
    hits:["b","a"].map(atom_id=>({atom_id,text:atom_id,kind:"line",review_required:true,page_index:1,
      polygon:[[1,1],[2,1],[2,2],[1,2]],readings:[{engine:"E10",text:atom_id},{engine:"E09",text:"a b",scope:"multiple_regions"}]}))
  } as EvidenceReceipt;
}
it("orders by physical column without renumbering evidence navigation",()=>{
  const byIndex=readingRows(sample());
  expect(byIndex.get(1)).toBe(byIndex.get(0));
  expect(byIndex.get(1)).toEqual({row:4,first:0,text:"a b",cells:[{index:1,column:0,text:"a"},{index:0,column:2,text:"b"}]});
});
it.each(["context","page","hidden","alternative","missing","single","repeated","overlap","different","wrong column"])("preserves the full list on %s",kind=>{
  const r=sample(),h=r.hits[0]!,group=r.source_rows![0]!;
  if(kind==="context")h.review_required=false;
  if(kind==="page")h.page_index++;
  if(kind==="hidden")h.polygon=[];
  if(kind==="alternative")h.readings!.push({engine:"E02",text:"other"});
  if(kind==="missing")r.hits.pop();
  if(kind==="single")delete h.readings![1]!.scope;
  if(kind==="repeated")r.hits.push(h);
  if(kind==="overlap")r.source_rows!.push(group);
  if(kind==="different")h.readings![1]!.text="another";
  if(kind==="wrong column")group.members[1]!.column_index=0;
  expect(readingRows(r).size).toBe(0);
});
