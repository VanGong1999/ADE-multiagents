import {get, qs} from "../api/client";
import type {JobList} from "../api/types";
import {useI18n} from "../i18n";
import {href} from "../router";
import {ErrorBanner, useAsync} from "./common";

export function AmountQueue({jobId,batchId,sequence}: {jobId:string;batchId:string;sequence:number}) {
  const {t} = useI18n();
  const page = useAsync(async signal => {
    const {data} = await get<JobList>(`/api/v1/jobs${qs({
      batch_id:batchId,amount_review:"pending",include_review_counts:"true",limit:20,
    })}`, signal);
    return {...data,sequence};
  },[batchId,sequence]);
  if (page.error) return <ErrorBanner error={page.error} onRetry={page.reload}/>;
  if (!page.data || page.data.sequence !== sequence) return null;

  const {jobs,next_cursor} = page.data;
  const current = jobs.findIndex(j=>j.job_id===jobId);
  const ordered = current<0 ? jobs : [...jobs.slice(current+1),...jobs.slice(0,current)];
  // Prefer the same review stage when moving between files. Never take a decision on navigation.
  const second = (i: number) => !!jobs[i]?.amount_review?.second;
  const next = ordered.find(j=>!!j.amount_review?.second === second(current)) ?? ordered[0];
  return <aside className="amount-queue" aria-label={t("amounts.queue")}>
    <div><a href={href({name:"jobs",batchId})}>{t("amounts.queue")}</a>
      <button type="button" className="link" disabled={page.loading} onClick={page.reload}>{t("jobs.refresh")}</button>
    </div>
    <span>{next_cursor ? t("amounts.more") : jobs.length ? t("amounts.remaining",{n:jobs.length}) : t("amounts.none")}</span>
    {next && <a href={href({name:"workbench",jobId:next.job_id,tab:"amounts"})}>
      {t("amounts.next")} · {next.filename || next.document_id} · {next.job_id.slice(-6)} →
    </a>}
  </aside>;
}
