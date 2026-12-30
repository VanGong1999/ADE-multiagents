import {expect,it} from "vitest";
import type {EvidenceReceipt,JobResult,ReviewNeed,ReviewRow} from "../api/types";
import {matchesReceipt,matchesSource,sourceHit,sourceRoutes} from "./sourceConflict";

const need:ReviewNeed={target:"page:0",atom_id:"a",source_atoms:["a","b"],reasons:["OCR_SOURCE_CONFLICT"]};
function example(...reviews: ReviewNeed[]){
  return {job_id:"j",document_id:"d",revision:2,verification:{reviews},
    document:{pages:[["a","b","c"],["d"]].map((keys,page_index)=>({page_index,
      atoms:keys.map(atom_id=>({kind:"line",atom_id,page_index}))}))}} as JobResult;
}
const link=sourceRoutes(example(need),"j").lines.get("b")!;
const row:ReviewRow={job_id:"j",document_id:"d",target:"page:0",id:"r",reason_codes:need.reasons,
  revision:2,status:"open",atom_id:"a"};
const receipt={revision:2,receipt_id:"receipt",coverage:{complete:true},
  hits:["c","b","a"].map(atom_id=>({atom_id,kind:"line",page_index:0,review_required:atom_id!=="c"}))} as EvidenceReceipt;

it("maps the selected line to its anchor but locates the actual hit independently of order",()=>{
  expect(link).toMatchObject({page:0,anchor:"a",atom:"b",revision:2});
  expect(matchesSource(row,link)).toBe(true);
  expect(matchesReceipt(receipt,link)).toBe(true);
  expect(sourceHit(receipt,link)).toBe(1);
});

it("keeps a page-only conflict separate from field or coverage work",()=>{
  const routes=sourceRoutes(example({...need,source_atoms:null},{...need,target:"page:1",reasons:["COVERAGE_GAP"]}),"j");
  expect([...routes.pages.keys()]).toEqual([0]);
  expect(routes.lines.size).toBe(0);
  expect(sourceRoutes(example(need),"other").pages.size).toBe(0);
});

it.each([["cross-page",["a","d"]],["missing",["a","ghost"]],["duplicated",["a","a"]],["wrong anchor",["b","a"]]] as const)(
  "does not link %s members",(_,ids)=>{
    expect(sourceRoutes(example({...need,source_atoms:[...ids]}),"j").lines.size).toBe(0);
  });

it("refuses an ambiguous line shared by multiple review groups",()=>{
  const routes=sourceRoutes(example(need,{...need,atom_id:"c",source_atoms:["c","b"]}),"j");
  expect(routes.lines.has("b")).toBe(false);
});

it("requires exact scope even when the anchor repeats",()=>{
  for(const patch of [{target:"page:1"},{document_id:"z"},{job_id:"z"},{revision:3},{atom_id:"b"},
    {reason_codes:["COVERAGE_GAP","OCR_SOURCE_CONFLICT"]}]){
    expect(matchesSource({...row,...patch},link)).toBe(false);
  }
});

it("does not treat adjacent lines as required evidence or reuse another version",()=>{
  for(const patch of [{revision:1},{coverage:{complete:false}},{receipt_id:""},{hits:receipt.hits.slice(1,2)},
    {hits:receipt.hits.map(h=>({...h,review_required:true}))},
    {hits:receipt.hits.map(h=>({...h,page_index:1}))},
    {hits:receipt.hits.map(h=>({...h,review_required:h.atom_id==="a"}))}]){
    expect(matchesReceipt({...receipt,...patch},link)).toBe(false);
  }
});
