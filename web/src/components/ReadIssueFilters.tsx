import { useI18n } from "../i18n";
import { readIssues, type ReadIssue } from "../router";

export function ReadIssueFilters({counts, selected, select}: {
  counts: Partial<Record<ReadIssue, number>>;
  selected: ReadIssue | null;
  select: (issue: ReadIssue | null) => void;
}) {
  const {t} = useI18n();
  return <div className="read-filters" role="group" aria-label={t("readFilter.title")}>
    {readIssues.filter(key=>counts[key]!=null || selected===key).map(key => <button type="button" key={key} data-read={key}
      disabled={!counts[key] && selected!==key} aria-pressed={selected===key}
      onClick={()=>select(selected===key ? null : key)}>
      {t(`readFilter.${key}`, {n:counts[key]??0})}
    </button>)}
    {selected && <button type="button" className="link" onClick={()=>select(null)}>
      {t("readFilter.clear")}
    </button>}
  </div>;
}
