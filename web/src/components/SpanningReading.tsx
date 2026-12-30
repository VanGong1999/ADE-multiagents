import {useI18n} from "../i18n";

// A whole-row observation may cover several cells. This offset is purely
// typographic. It must never become a candidate, a box or an agreement vote.
export function uniqueFragment(row:string, cell:string) {
  const part=cell.trim();
  if (part.length<2 || part.length>120 || row.length>2000 || row.trim()===part) return null;
  const start=row.indexOf(part);
  if (start<0 || start!==row.lastIndexOf(part)) return null;
  const before=row.slice(0,start),after=row.slice(start+part.length);
  if (/^\p{Nd}/u.test(part) && /[\p{Nd}a-zA-Z.,，．:：/／+＋−－%％-]$/u.test(before)) return null;
  if (/\p{Nd}$/u.test(part) && /^[\p{Nd}a-zA-Z.,，．:：/／+＋−－%％-]/u.test(after)) return null;
  if (/^\p{L}/u.test(part) && /\p{L}$/u.test(before)) return null;
  if (/\p{L}$/u.test(part) && /^\p{L}/u.test(after)) return null;
  return {before,part,after};
}

export function SpanningReading({row,cell}:{row:string;cell:string}) {
  const {t}=useI18n();
  const match=uniqueFragment(row,cell);
  if (!match) return <>{row}</>;
  return <>{match.before}<mark className="fragment-match" title={t("read.fragment")}>{match.part}</mark>{match.after}</>;
}
