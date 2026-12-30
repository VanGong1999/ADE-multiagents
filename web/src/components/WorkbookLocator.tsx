import { useState } from "react";
import { useI18n } from "../i18n";
import { href, parse, type SourceFocus, type FieldFocus } from "../router";

type Location = { code: string; jobId: string; source?: SourceFocus; field?: FieldFocus };

export function readLocations(text: string) {
  const locations = new Map<string, Location>();
  const codes = text.trim().split(/\r\n?|\n/, 201);
  if (text.length > 180000 || codes.length > 200) return { locations, error: -1 };
  for (const [i, row] of codes.entries()) {
    const code = row.trim();
    if (!code) continue;
    // Only canonical local source routes, never external URLs or arbitrary navigation.
    const route = parse(code);
    if (route.name !== "workbench" || (!route.source && !route.field?.name) || href(route) !== code) {
      locations.clear();
      return { locations, error: i + 1 };
    }
    locations.set(code, { code, jobId: route.jobId, source: route.source, field: route.field });
  }
  return { locations, error: 0 };
}

export function WorkbookLocator() {
  const { t } = useI18n();
  const [input, setInput] = useState("");
  const { locations, error } = readLocations(input);
  return <details className="workbook-locator panel">
    <summary>{t("locator.open")}</summary>
    <p className="meta">{t("locator.hint")}</p>
    <textarea value={input} rows={2} spellCheck={false} autoComplete="off"
      aria-label={t("locator.input")} placeholder={t("locator.input")}
      onChange={e=>setInput(e.target.value.slice(0,180001))}/>
    {input && <div className="toolbar">
      <strong role="status">{error < 0 ? t("locator.limit") : error
        ? t("locator.invalid",{n:error}) : t("locator.count",{n:locations.size})}</strong>
      <button type="button" onClick={()=>setInput("")}>{t("locator.clear")}</button>
    </div>}
    {!!locations.size && <ol>{Array.from(locations.values(), ({code,jobId,source,field}) =>
      <li key={code}><a href={code}>
        <span>{source ? t("lookup.page",{n:source.page+1}) : t("locator.field")} · v{source?.revision ?? field?.revision}</span>
        <code>{jobId}</code><b>{field?.name ?? source?.atom ?? t("locator.page")} ↗</b>
      </a></li>)}</ol>}
  </details>;
}
