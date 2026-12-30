import { useState } from "react";

import { ReviewPagination, useReviewPage } from "../components/useReviewPage";
import type { ReviewRow } from "../api/types";
import { Empty, ErrorBanner, Loading, Status } from "../components/common";
import { ReviewPanel } from "../components/ReviewPanel";
import { useI18n } from "../i18n";
import { reviewReason, reviewTarget } from "../i18n/reviewReason";
import { href } from "../router";

const STATUSES = ["open", "claimed", "in_progress", "awaiting_second_review", "resolved", "stale", ""];

export default function Reviews() {
  const { t } = useI18n();
  const [status, setStatus] = useState("open");
  // The decided item drops out of the filtered list; keep it pinned so the outcome stays visible.
  const [current, setCurrent] = useState<ReviewRow | null>(null);
  const selected = current?.id ?? null;
  const rows = useReviewPage(status);
  const list = rows.data ?? [];
  return (
    <>
      <div className="page-heading"><div><h1>{t("review.title")}</h1><p>{t("review.queueHelp")}</p></div></div>
      <div className="toolbar">
        <label htmlFor="rv-status" style={{ margin: 0 }}>
          {t("jobs.status")}
        </label>
        <select id="rv-status" value={status} onChange={(e) => { rows.reset(); setStatus(e.target.value); }}>
          {STATUSES.map((s) => (
            <option key={s} value={s}>
              {s ? t(`status.${s}` as "status.open") : t("jobs.all")}
            </option>
          ))}
        </select>
        <span className="spacer" />
        <button type="button" onClick={rows.reload}>
          {t("review.refresh")}
        </button>
      </div>
      <ReviewPagination page={rows}/>
      {rows.error ? <ErrorBanner error={rows.error} onRetry={rows.reload} /> : null}
      {rows.loading && !rows.data ? <Loading /> : null}
      {rows.data && list.length === 0 ? <Empty /> : null}
      <div className="grid2">
        {list.length > 0 ? (
          <div className="panel table-scroll" style={{ padding: 0 }}>
            <table className="data" aria-label={t("review.title")}>
              <thead>
                <tr>
                  <th>{t("review.target")}</th>
                  <th>{t("review.reason")}</th>
                  <th>{t("jobs.status")}</th>
                  <th>{t("review.job")}</th>
                </tr>
              </thead>
              <tbody>
                {list.map((r) => (
                  <tr key={r.id} className="clickable" aria-selected={r.id === selected} onClick={() => setCurrent(r)}>
                    <td>
                      <button type="button" className="link mono" onClick={() => setCurrent(r)}>
                        {r.target ? reviewTarget(r.target, t) : r.atom_id ?? r.id}
                      </button>
                    </td>
                    <td title={r.reason_codes.join(", ")}>{r.reason_codes.map(code => reviewReason(code, t)).join(" · ")}</td>
                    <td>
                      <Status value={r.status} />
                    </td>
                    <td>
                      <a href={href({ name: "workbench", jobId: r.job_id, tab:"reviews", reviewId:r.id })} className="mono" title={r.job_id} aria-label={r.job_id}>
                        {r.job_id.slice(-8)}
                      </a>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : null}
        {current ? (
          <div className="panel">
            <p>
              <a href={href({ name: "workbench", jobId: current.job_id, tab:"reviews", reviewId:current.id })}>{t("review.openWorkbench")}</a>
            </p>
            <ReviewPanel key={current.id} itemId={current.id} onRefresh={rows.reload} onClaimChange={rows.reload} onDone={rows.reload} />
          </div>
        ) : null}
      </div>
    </>
  );
}
