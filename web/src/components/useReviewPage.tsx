import { useState } from "react";

import { get, qs } from "../api/client";
import type { ReviewRow } from "../api/types";
import { useI18n } from "../i18n";
import { useAsync } from "./common";

export function useReviewPage(status: string, jobId?: string, conflictsOnly = false, amountsOnly = false, field?: {path:string; revision:number} | {page:number; revision:number; anchor?:string}, reviewId?:string, fieldName?:string) {
  const scope = JSON.stringify([status, jobId, conflictsOnly, amountsOnly, field, reviewId, fieldName]);
  const [position, setPosition] = useState({ scope, cursors: [null] as (string | null)[] });
  const cursors = position.scope === scope ? position.cursors : [null];
  const source = field && "page" in field ? field : undefined;
  const path = `/api/v1/reviews${qs({ status: status || "all", job_id: jobId, review_id: reviewId, field_name: fieldName || undefined, field_path: field && "path" in field ? field.path : undefined, source_page:source?.page, source_anchor:source?.anchor, revision: field?.revision, source_conflicts_only: conflictsOnly ? "true" : undefined, amount_alerts_only: amountsOnly ? "true" : undefined, limit: 50, cursor: cursors.at(-1) })}`;
  const query = useAsync(async signal => {
    const { data } = await get<{ reviews: ReviewRow[]; next_cursor: string | null }>(path, signal);
    return { ...data, path };
  }, [path]);
  const page = query.data?.path === path ? query.data : null;
  return {
    ...query, data: page?.reviews ?? null, pageIndex: cursors.length,
    reset: () => setPosition({ scope, cursors: [null] }),
    previous: cursors.length > 1 ? () => setPosition({ scope, cursors: cursors.slice(0, -1) }) : null,
    next: page?.next_cursor ? () => setPosition({ scope, cursors: [...cursors, page.next_cursor] }) : null,
  };
}

export function ReviewPagination({ page }: { page: ReturnType<typeof useReviewPage> }) {
  const { t } = useI18n();
  if (!page.next && !page.previous) return null;
  return <div className="toolbar">
    <button type="button" disabled={!page.previous || page.loading} onClick={() => page.previous?.()}>{t("flow.previous")}</button>
    <span>{t("workbench.page", { n: page.pageIndex })}</span>
    <button type="button" disabled={!page.next || page.loading} onClick={() => page.next?.()}>{t("flow.next")}</button>
  </div>;
}
