import {expect,it} from "vitest";
import type {JobSummary,TraceNode} from "../api/types";
import {href,parse,type Route} from "../router";
import {issuePages} from "./agentIssues";
import {filters,matchesCheck,pageTotals} from "./pageComparison";

it("round trips each batch and attempt filter and ignores untrusted keys",()=>{
  const batchId="batch_"+"a".repeat(32);
  for(const check of filters){
    const batch:Route={name:"jobs",batchId,check};
    const detail:Route={name:"workbench",jobId:"job",tab:"timeline",focus:{id:"reconcile",attempt:2,check}};
    expect(parse(href(batch))).toEqual(batch);
    expect(parse(href(detail))).toEqual(detail);
  }
  for(const tail of ["0/agree","1/__proto__","1/conflict/extra","-1/read_gaps","1/","9/%23"]){
    expect(parse("#/jobs/job/timeline/checks/"+tail)).toEqual({name:"workbench",jobId:"job",tab:"timeline"});
  }
  expect(parse("#/jobs/job/timeline/reconcile/1")).toMatchObject({focus:{id:"reconcile",attempt:1}});
});

it("counts affected pages separately and distinguishes missing coverage from a known zero",()=>{
  const comparison={pages:1,multiple_lineages:1,agree:0,conflict:1,single_lineage:0,no_comparable_text:0,optional_missing:0};
  const jobs=[comparison,{...comparison,read_gaps:1},{...comparison,read_gaps:0}].map(c=>({progress:{comparison:c}})) as JobSummary[];
  expect(pageTotals(jobs)).toMatchObject({reported:3,checked:2,counts:{pages:3,read_gaps:1,conflict:3}});
  const row={page_index:7,sources:2,comparison:"conflict",read_gap:"reader_failed"} as const;
  expect(filters.filter(k=>matchesCheck(row,k))).toEqual(["multiple_lineages","conflict","read_gaps"]);
  expect(matchesCheck({page_index:3,comparison:"single_lineage"},"read_gaps")).toBe(false);
});

it("keeps failures in history without marking the recovered reader incomplete",()=>{
  const runs:NonNullable<TraceNode["recognition_sources"]>=(["failed","ok"] as const).map(status=>({
    page_index:1,engine:"E10",status,scope:null,observations:null,cache:null,
  }));
  const pages=issuePages([{page_index:1},{page_index:3,read_gap:"empty_peer"}],undefined,new Set(),new Map(),new Map([[1,runs]]));
  expect([...pages.incomplete]).toEqual([3]);
});
