import type { BatchArenaView } from "../api/types";

type Doc = BatchArenaView["batch"]["files"][number];
type Page = NonNullable<Doc["ocr_pages"]>[number];
export const edits = (p: Page) => p.insertions + p.deletions + p.substitutions;

export function compareBatch(base: BatchArenaView, current: BatchArenaView) {
  const a = base.batch, b = current.batch;
  if (base.dataset !== current.dataset || !a.ocr || !b.ocr ||
    a.ocr.metric !== b.ocr.metric || a.files.length !== b.files.length) return null;
  const docs = new Map(a.files.map(f => [f.sample, f]));
  const pages = [];
  const changed = [];
  for (const doc of b.files) {
    const prev = docs.get(doc.sample);
    if (!prev || !prev.source_digest_matched || !doc.source_digest_matched ||
      prev.template !== doc.template || prev.pages !== doc.pages ||
      prev.ocr_pages?.length !== doc.pages || doc.ocr_pages?.length !== doc.pages ||
      prev.critical_fields.length !== doc.critical_fields.length) return null;
    const byPage = new Map(prev.ocr_pages.map(p => [p.page,p]));
    for (const page of doc.ocr_pages) {
      const before = byPage.get(page.page);
      if (!before || before.reference_chars !== page.reference_chars) return null;
      pages.push({sample:doc.sample, before, page, delta:edits(page)-edits(before)});
    }
    const fields = new Map(prev.critical_fields.map(f=>[f.path,f]));
    for (const field of doc.critical_fields) {
      const before = fields.get(field.path);
      if (!before || ["inserted","absent"].includes(before.status) !== ["inserted","absent"].includes(field.status)) return null;
      if (before.status !== field.status || before.strict_match !== field.strict_match) {
        changed.push({sample:doc.sample, before, field});
      }
    }
  }
  pages.sort((x,y)=>Math.abs(y.delta)-Math.abs(x.delta));
  return {pages, changed, before:a.ocr, after:b.ocr};
}
