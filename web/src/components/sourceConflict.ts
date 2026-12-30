import type { EvidenceReceipt, JobResult, ReviewRow } from "../api/types";

export interface SourceTarget {
  job: string;
  document: string;
  revision: number;
  page: number;
  anchor?: string;
  atom?: string;
  required?: readonly string[];
}

export interface SourceRoutes {
  pages: Map<number, SourceTarget>;
  lines: Map<string, SourceTarget>;
}

// Only the committed verification record can assign a line to a review group.
// A client-side text difference alone never creates a review target.
export function sourceRoutes(result: JobResult, job: string): SourceRoutes {
  const pages = new Map<number,SourceTarget>();
  const lines = new Map<string,SourceTarget>();
  const routes = {pages,lines};
  if (result.job_id !== job || !result.document_id || !Number.isInteger(result.revision) || result.revision<1)
    return routes;
  const byPage = new Map(result.document.pages.map(p=>[p.page_index,p]));
  const owners = new Map<string,number>();
  for (const page of byPage.values()) for (const a of page.atoms) {
    if (a.kind==="line" && a.page_index===page.page_index)
      owners.set(a.atom_id, owners.has(a.atom_id) ? -1 : a.page_index);
  }
  const seen = new Set<string>();
  for (const need of result.verification.reviews) {
    if (need.reasons[0]!=="OCR_SOURCE_CONFLICT" || !/^page:(0|[1-9]\d*)$/.test(need.target)) continue;
    const page = Number(need.target.slice(5));
    if (!byPage.has(page)) continue;
    const link = {job,document:result.document_id,revision:result.revision,page};
    pages.set(page,link);
    const group=need.source_atoms;
    const anchor=need.atom_id;
    if (!anchor || !group?.length || group[0]!==anchor ||
        group.some(id=>owners.get(id)!==page) || new Set(group).size!==group.length) continue;
    for (const atom of group) {
      if (seen.has(atom)) lines.delete(atom);
      else lines.set(atom,{...link,anchor,atom,required:group});
      seen.add(atom);
    }
  }
  return routes;
}

export function matchesSource(row:ReviewRow,target:SourceTarget) {
  return row.job_id===target.job && row.document_id===target.document &&
    row.revision===target.revision && row.target==="page:"+target.page &&
    row.reason_codes[0]==="OCR_SOURCE_CONFLICT" && (!target.anchor || row.atom_id===target.anchor);
}

export function matchesReceipt(receipt:EvidenceReceipt, target:SourceTarget) {
  if (!receipt.receipt_id || receipt.revision!==target.revision || !receipt.coverage?.complete) return false;
  const lines = receipt.hits.filter(h=>h.review_required);
  if (!lines.length || lines.some(h=>h.page_index!==target.page || h.kind!=="line")) return false;
  const observed = new Set(lines.map(h=>h.atom_id));
  if (observed.size!==lines.length || (target.anchor && !observed.has(target.anchor))) return false;
  if (target.required && (target.required.length!==observed.size || !target.required.every(id=>observed.has(id))))
    return false;
  return !target.atom || observed.has(target.atom);
}

export function sourceHit(receipt:EvidenceReceipt, target:SourceTarget) {
  if (receipt.revision!==target.revision || !target.atom) return -1;
  return receipt.hits.findIndex(h=>h.review_required && h.kind==="line" &&
    h.page_index===target.page && h.atom_id===target.atom);
}
