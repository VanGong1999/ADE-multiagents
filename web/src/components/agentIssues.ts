import type {PageRoute,TraceNode} from "../api/types";
import type {PageCounts} from "./readingRows";

export const issueTypes = ["numbers","text","segments","regional","incomplete"] as const;
export type Issue = typeof issueTypes[number];
type Outcome = NonNullable<TraceNode["page_outcomes"]>[number];

// Page counts overlap. Only observed differences count as numeric or textual disputes.
// A failed route, an absent peer or a fragmented line cannot corroborate a reading.
export function issuePages(
  pages:Outcome[], counts:Map<number,PageCounts>|undefined,
  regional:Set<number>, routes:Map<number,PageRoute>,
  sources:Map<number,NonNullable<TraceNode["recognition_sources"]>>,
) {
  const buckets:Record<Issue,Set<number>>={
    numbers:new Set(),text:new Set(),segments:new Set(),regional:new Set(),incomplete:new Set(),
  };
  for(const p of pages){
    const id=p.page_index, lines=counts?.get(id);
    if(lines?.numbers)buckets.numbers.add(id);
    if(lines?.different || (p.comparison==="conflict" && !lines?.numbers))buckets.text.add(id);
    if(lines?.segments)buckets.segments.add(id);
    if(regional.has(id))buckets.regional.add(id);
    const records=sources.get(id)??[];
    const recovered=new Set(records.filter(r=>r.status==="ok").map(r=>r.engine));
    if(p.read_gap || p.received===false || p.comparison==="optional_missing" || p.comparison==="no_comparable_text" ||
        records.some(r=>r.status==="failed" && !recovered.has(r.engine)) ||
        routes.get(id)?.skipped?.some(r=>!recovered.has(r.engine) && ["budget","health","missing_capability","scope_inactive"].includes(r.reason)))
      buckets.incomplete.add(id);
  }
  return {...buckets,any:new Set(issueTypes.flatMap(kind=>[...buckets[kind]]))};
}
