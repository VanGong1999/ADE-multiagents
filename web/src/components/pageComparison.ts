import type { TraceNode, FirstRead, JobSummary, PageComparison } from "../api/types";

import {readFailures, type ReadFailure} from "../api/types";
import type { ReadIssue } from "../router";

export function issueCount(receipt:FirstRead, key:ReadIssue) {
  return ({...receipt.issues, ...receipt.failure_pages})[key] ?? 0;
}

export function failureTotals(receipts:FirstRead[]) {
  const counts:Partial<Record<ReadFailure,number>> = {};
  for(const receipt of receipts) {
    for(const key of readFailures) {
      const n=receipt.failure_pages?.[key];
      if(n) counts[key]=(counts[key]??0)+n;
    }
  }
  return counts;
}

export const outcomes=["agree","conflict","single_lineage","no_comparable_text","optional_missing"] as const;
export const filters=["multiple_lineages",...outcomes,"read_gaps"] as const;
export type ComparisonFilter=typeof filters[number];

export function isCheck(value?:string):value is ComparisonFilter {
  return filters.some(k=>value===k);
}

export function checkLabel(k:ComparisonFilter) {
  return k==="multiple_lineages"?"batchChecks.multiple":`ade.${k}` as const;
}

export function matchesCheck(p:NonNullable<TraceNode["page_outcomes"]>[number],key:ComparisonFilter) {
  if (key==="multiple_lineages") return (p.sources??0)>=2;
  if (key==="read_gaps") return !!p.read_gap;
  return p.comparison===key;
}

export function pageTotals(jobs:JobSummary[]) {
  const counts:Required<PageComparison>={read_gaps:0,pages:0,multiple_lineages:0,agree:0,conflict:0,single_lineage:0,
    no_comparable_text:0,optional_missing:0};
  let reported=0, checked=0;
  for(const {progress} of jobs) {
    const comparison=progress?.comparison;
    if (!comparison) continue;
    reported++;
    if (comparison.read_gaps!=null) checked++;
    counts.pages+=comparison.pages;
    for (const k of filters) counts[k]+=comparison[k]??0;
  }
  return {reported,checked,counts};
}

export function readingIssues(receipts:FirstRead[]) {
  const totals={affected:0,failed:0,empty:0,unread:0};
  for (const {issues} of receipts) {
    if (!issues) continue;
    totals.affected+=issues.affected;
    totals.failed+=issues.failed;
    totals.empty+=issues.empty;
    totals.unread+=issues.unread;
  }
  return totals;
}
