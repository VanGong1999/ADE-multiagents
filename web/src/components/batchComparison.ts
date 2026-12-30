import type {RevisionCompare} from "../api/types";

export const reviewFilters=["all","money","numbers","regions","fields","tables","uncertain","different"] as const;
export type ReviewFilter=typeof reviewFilters[number];

export function summarizeComparison(data:RevisionCompare, document:string, source:number, target:number) {
  const readings=data.readings;
  const check=readings?.crosscheck;
  if(data.document_id!==document || data.base.revision!==source || data.other.revision!==target ||
     source>=target || !readings || check?.status!=="compared") throw new Error("comparison");
  const c=check.counts;
  const counts=readings.counts;
  const fields=counts ? counts.different+counts.only_base+counts.only_other : 0;
  const unresolved=readings.unresolved?.length??0;
  const citations=readings.field_review?.filter(row=>row.status!=="dual").length??0;
  let conflicts=0, unconfirmed=0, limited=!!check.omitted;
  let regionGaps=0;
  let numberPages=0,symbolChanges=0,stampHits=0,moneyChanges=0;
  for(const page of check.pages??[]){
    regionGaps+=page.region_gaps?.length??0;
    if(page.region_limited || page.number_limited || (page.table_review?.context_count??0)>(page.table_review?.context_diffs?.length??0))limited=true;
    if(page.status==="digits" || page.number_diffs?.length || page.number_limited)numberPages++;
    for(const diff of page.number_diffs??[]){
      if(diff.symbols?.length)symbolChanges++;
      if(diff.money)moneyChanges++;
      if(diff.base?.stamp_context)stampHits++;
      if(diff.other?.stamp_context)stampHits++;
    }
    if(!page.cny_review)continue;
    limited ||= page.cny_review.limited;
    for(const entry of page.cny_review.rows){
      if(entry.status==="conflict")conflicts++;
      else if(entry.status!=="both")unconfirmed++;
    }
  }
  return {
    regionGaps,numberPages:Math.max(numberPages,c.digits??0),symbolChanges,stampHits,moneyChanges,
    differences:(c.digits??0)+(c.different??0)+(c.spacing??0),
    uncertain:(c.missing??0)+(c.same_engine??0)+(c.unverified??0)+(check.unconfirmed_changes??0),
    tableIssuePages:check.table_issue_pages??0,cells:check.table_counts,fields,unresolved,citations,conflicts,unconfirmed,limited,
  };
}

export type ComparisonSummary=ReturnType<typeof summarizeComparison>;
export function matchesReview(filter:ReviewFilter,row:{summary?:ComparisonSummary;state:string;partial?:boolean}){
  if(filter==="all")return true;
  const s=row.summary;
  if(filter==="uncertain")return !!(row.partial||row.state==="partial"||row.state==="unchecked"||
    row.state==="failed"||row.state==="cancelled"||row.state==="unavailable"||s?.uncertain||s?.limited);
  if(!s)return false;
  if(filter==="regions")return s.regionGaps>0;
  if(filter==="numbers")return s.numberPages>0;
  if(filter==="money")return !!(s.conflicts||s.unconfirmed||s.moneyChanges);
  if(filter==="fields")return !!(s.fields||s.unresolved||s.citations);
  if(filter==="tables")return !!(s.tableIssuePages||s.cells?.context_count||s.cells?.changed||s.cells?.unverified||s.cells?.unpaired);
  return s.differences>0;
}
