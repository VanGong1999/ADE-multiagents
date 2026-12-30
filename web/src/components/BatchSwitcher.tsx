import {useEffect, useRef, useState} from "react";
import {get, qs} from "../api/client";
import type {JobList, JobSummary} from "../api/types";
import {useSession} from "../session";
import {href} from "../router";
import {useI18n} from "../i18n";
import {Icon} from "./Icon";
import {ErrorBanner, Loading, Status, useAsync} from "./common";
import {BatchProgress, BatchReviewLinks} from "./BatchProgress";

export function BatchSwitcher({job}: {job:JobSummary}) {
  const {t} = useI18n();
  const dialog = useRef<HTMLDialogElement>(null);
  const [open,setOpen] = useState(false);
  return <>
    <button type="button" className="batch-switch" aria-haspopup="dialog"
      aria-label={t("groups.switch",{file:job.filename || job.document_id})} title={job.document_id}
      onClick={()=>{setOpen(true);dialog.current?.showModal();}}>
      <Icon name="file" size={15}/><span>{job.filename || job.document_id}</span><Icon name="chevron" size={13}/>
    </button>
    <dialog ref={dialog} className="batch-dialog" aria-label={t("groups.open")}
      onKeyDown={e=>e.stopPropagation()} onClose={()=>setOpen(false)}
      onClick={e=>{if ((e.target as Element).closest("a")) dialog.current?.close();}}>
      <header>
        <strong>{t("groups.title")} · {job.batch_id?.slice(-8)}</strong>
        <a href={href({name:"jobs",batchId:job.batch_id!})}>{t("groups.open")}</a>
        <button className="icon-button" type="button" aria-label={t("common.close")}
          onClick={()=>dialog.current?.close()}><Icon name="close" size={16}/></button>
      </header>
      {open && job.batch_id && <BatchFiles batchId={job.batch_id} current={job.job_id}/>}
    </dialog>
  </>;
}

function BatchFiles({batchId,current}: {batchId:string;current:string}) {
  const {t}=useI18n();
  const review=useSession().can("reviews:read");
  const page=useAsync(async signal=>(await get<JobList>(`/api/v1/jobs${qs({
    batch_id:batchId,include_progress:"true",include_review_counts:review?"true":undefined,limit:20,
  })}`,signal)).data,[batchId,review]);
  const active = page.data?.jobs.some(j=>["queued","running","cancelling"].includes(j.status));
  useEffect(()=>{
    if (!active || page.loading || page.error) return;
    const timer=window.setTimeout(page.reload,2500);
    return ()=>window.clearTimeout(timer);
  },[active,page.loading,page.error,page.reload]);
  if (page.error) return <ErrorBanner error={page.error} onRetry={page.reload}/>;
  if (!page.data) return <Loading/>;
  return <>
    <p>{t("groups.latest")}</p>
    {page.data.jobs.map(j=><div className="batch-file-row" key={j.job_id} data-current={j.job_id===current}>
      <div>
        <a aria-current={j.job_id===current?"page":undefined} href={href({name:"workbench",jobId:j.job_id})}>
          {j.filename || j.document_id}
        </a>
        <small>{j.job_id.slice(-8)} {j.job_id===current && t("groups.current")}</small>
      </div>
      <BatchProgress job={j}/>
      <div><Status value={j.status}/>{review && <BatchReviewLinks job={j}/>}</div>
    </div>)}
    {page.data.next_cursor && <a href={href({name:"jobs",batchId})}>{t("jobs.more")}</a>}
  </>;
}
