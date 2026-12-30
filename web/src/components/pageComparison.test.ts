import {expect,it} from "vitest";
import {pageTotals,outcomes,readingIssues,issueCount,failureTotals} from "./pageComparison";
import type {JobSummary} from "../api/types";

it("keeps unavailable comparisons out of page counts and does not double count independent sources",()=>{
  const comparison={agree:2,conflict:3,single_lineage:5,no_comparable_text:1,optional_missing:1,pages:12,multiple_lineages:4};
  const jobs=[{}, {progress:{}}, {progress:{comparison}},{progress:{comparison}}] as JobSummary[];
  const {counts,reported}=pageTotals(jobs);
  expect(reported).toBe(2);
  expect(counts.multiple_lineages).toBe(8);
  expect(outcomes.reduce((total,k)=>total+counts[k],0)).toBe(counts.pages);
  expect(counts.pages).toBe(24);
});

it("keeps the physical page total independent of overlapping failed and empty sources",()=>{
  const blank={pages:1,dual_ocr_pages:0,engine_pages:{}};
  const failed={...blank,issues:{affected:1,failed:1,empty:1,unread:1}};
  const mixed={...blank,engine_pages:{E04:1},issues:{affected:1,failed:1,empty:0,unread:0}};
  expect(readingIssues([blank,failed,mixed])).toEqual({affected:2,failed:2,empty:1,unread:1});
  expect(readingIssues([mixed]).affected).toBe(1);
});

it("counts only recorded failure causes and retains the original page totals",()=>{
  const legacy={pages:1,dual_ocr_pages:0,engine_pages:{}};
  const current={...legacy,issues:{affected:1,failed:1,empty:0,unread:0},failure_pages:{timeout:1,memory:1}};
  expect(issueCount(legacy,"memory")).toBe(0);
  expect(issueCount(current,"failed")).toBe(1);
  expect(issueCount(current,"memory")).toBe(1);
  expect(failureTotals([legacy,current,current])).toEqual({timeout:2,memory:2});
});
