import {expect,it} from "vitest";
import type {RevisionCompare} from "../api/types";
import {summarizeComparison,matchesReview} from "./batchComparison";

const response={
  document_id:"doc",base:{revision:1},other:{revision:3},
  readings:{
    counts:{different:2,only_other:1,only_base:3},
    field_review:[{status:"page"},{status:"dual"}],
    unresolved:[{reason:"withheld"}],
    crosscheck:{status:"compared",counts:{digits:2,missing:3,same_engine:1},omitted:0,
      table_counts:{matched:2,changed:0,unverified:0,unpaired:1},
      pages:[{cny_review:{limited:true,rows:["conflict","both","single","unpaired","unverified"].map(status=>({status,quote:"sensitive"}))}}]}
  }
} as unknown as RevisionCompare;

it("counts review signals without retaining raw values or quotes",()=>{
  const summary=summarizeComparison(response,"doc",1,3);
  expect(summary).toMatchObject({differences:2,uncertain:4,fields:6,citations:1,unresolved:1,
    conflicts:1,unconfirmed:3,limited:true});
  expect(JSON.stringify(summary)).not.toContain("sensitive");
  const entry={summary,state:"succeeded"};
  expect(matchesReview("money",entry)).toBe(true);
  expect(matchesReview("tables",entry)).toBe(true);
  expect(matchesReview("fields",entry)).toBe(true);
  expect(matchesReview("uncertain",{...entry,summary:{...summary,uncertain:0}})).toBe(true);
  expect(matchesReview("uncertain",{state:"unchecked"})).toBe(true);
  expect(matchesReview("money",{state:"unchecked"})).toBe(false);
});
it("rejects a different file, a stale version pair or a source mismatch",()=>{
  expect(()=>summarizeComparison(response,"other",1,3)).toThrow();
  expect(()=>summarizeComparison(response,"doc",2,3)).toThrow();
  const wrong=structuredClone(response);
  wrong.readings!.crosscheck!.status="source_mismatch";
  expect(()=>summarizeComparison(wrong,"doc",1,3)).toThrow();
});
it("surfaces symbol-only pages and truncated numeric comparisons without storing values",()=>{
  const data=structuredClone(response);
  const check=data.readings!.crosscheck!;
  check.counts={different:1};
  check.pages=[{status:"different",number_limited:true,number_diffs:[{
    base:{number:"123456",stamp_context:true},other:{number:"123.456"},symbols:["separator"]
  }]}] as unknown as typeof check.pages;
  const summary=summarizeComparison(data,"doc",1,3);
  expect(summary).toMatchObject({numberPages:1,symbolChanges:1,stampHits:1,limited:true});
  expect(matchesReview("numbers",{state:"succeeded",summary})).toBe(true);
  expect(matchesReview("uncertain",{state:"succeeded",summary})).toBe(true);
  expect(JSON.stringify(summary)).not.toContain("123456");
});
it("keeps the affected cell count without carrying table labels into the batch summary",()=>{
  const data=structuredClone(response);
  const check=data.readings!.crosscheck!;
  check.counts={different:1};
  check.table_counts={matched:3,changed:1,unverified:13,unpaired:0,context_count:13};
  check.pages=[{status:"different",table_review:{
    context_count:13,context_diffs:[{sources:[{base:{text:"private label"}}]}]
  }}] as unknown as typeof check.pages;
  const summary=summarizeComparison(data,"doc",1,3);
  expect(summary.cells?.context_count).toBe(13);
  expect(summary.limited).toBe(true);
  expect(matchesReview("tables",{state:"succeeded",summary})).toBe(true);
  expect(JSON.stringify(summary)).not.toContain("private label");
});

it("keeps differences with unknown independence in both review filters",()=>{
  const data=structuredClone(response);
  const check=data.readings!.crosscheck!;
  check.counts={digits:1,same_engine:1};
  check.unconfirmed_changes=1;
  check.pages=[];
  const summary=summarizeComparison(data,"doc",1,3);
  expect(summary).toMatchObject({differences:1,uncertain:2,numberPages:1});
  for(const filter of ["different","numbers","uncertain"] as const){
    expect(matchesReview(filter,{state:"succeeded",summary})).toBe(true);
  }
});

it("finds money scale changes without requiring a written Chinese amount",()=>{
  const data=structuredClone(response);
  const check=data.readings!.crosscheck!;
  check.counts={different:1};
  check.pages=[{status:"different",number_diffs:[{money:true,symbols:["scale"],base:{number:"100",after:"元"},other:{number:"100",after:"万元"}}]}] as unknown as typeof check.pages;
  const summary=summarizeComparison(data,"doc",1,3);
  expect(summary).toMatchObject({moneyChanges:1,symbolChanges:1,numberPages:1,conflicts:0,unconfirmed:0});
  for(const filter of ["money","numbers","different"] as const){
    expect(matchesReview(filter,{state:"succeeded",summary})).toBe(true);
  }
  expect(JSON.stringify(summary)).not.toContain("万元");
});

it("filters isolated readings without keeping source text in the batch",()=>{
  const data=structuredClone(response);
  const check=data.readings!.crosscheck!;
  check.pages=[{page_index:0,status:"different",engines:[["E04"],["E09"]],base:null,other:null,
    region_gaps:[{side:"other",atom_id:"a",excerpt:"sensitive",clipped:false}],region_limited:true}];
  const summary=summarizeComparison(data,"doc",1,3);
  expect(summary).toMatchObject({regionGaps:1,limited:true});
  expect(matchesReview("regions",{state:"succeeded",summary})).toBe(true);
  expect(matchesReview("regions",{state:"succeeded",summary:{...summary,regionGaps:0}})).toBe(false);
  expect(JSON.stringify(summary)).not.toContain("sensitive");
});
