import {useEffect, useRef, useState} from "react";
import {href} from "../router";
import {useSession} from "../session";
import {useI18n} from "../i18n";
import {reviewReason} from "../i18n/reviewReason";
import {ErrorBanner, Loading, Status} from "./common";
import {ReviewPanel, type Locate} from "./ReviewPanel";
import {matchesSource, type SourceTarget} from "./sourceConflict";
import {ReviewPagination, useReviewPage} from "./useReviewPage";

export function SourceReview({target,back,locate,refresh}:{
  target:SourceTarget; back:()=>void; locate:(value:Locate)=>void; refresh:()=>void;
}) {
  const {t}=useI18n();
  const {can}=useSession();
  const [selected,setSelected]=useState<string>();
  const rows=useReviewPage("all",target.job,true,false,target);
  const heading=useRef<HTMLHeadingElement>(null);
  useEffect(()=>{
    heading.current?.focus({preventScroll:true});
    heading.current?.scrollIntoView({block:"start"});
  },[]);
  const matches=rows.data?.every(r=>matchesSource(r,target)) &&
    (!target.anchor || (rows.data.length===1 && !rows.next));
  const items=matches ? rows.data : null;
  const current=items?.length===1 ? items[0] : items?.find(row=>row.id===selected);
  const scope = current?.atom_id && !target.anchor ? {...target,anchor:current.atom_id} : target;
  return <section className="source-queue" aria-label={t("sourceQueue.title")}>
    <header>
      <h3 tabIndex={-1} ref={heading}>{t("sourceQueue.title")} · {t("workbench.page",{n:target.page+1})}</h3>
      <button type="button" className="link" onClick={back}>← {t("ade.backToFlow")}</button>
    </header>
    <p className="meta">{t("workbench.reviewRevision",{n:target.revision})} · {t(target.atom?"sourceQueue.lineHelp":"sourceQueue.pageHelp")}</p>
    {rows.error ? <ErrorBanner error={rows.error} onRetry={rows.reload}/> : !rows.data ? <Loading/> :
      !items?.length ? <p role="alert">{t("sourceQueue.mismatch")}</p> : <>
        <ReviewPagination page={rows}/>
        {items.length>1 && <div className="source-groups">
          {items.map(row=><button type="button" key={row.id} aria-pressed={current?.id===row.id}
            onClick={()=>setSelected(row.id)}>
            {reviewReason(row.reason_codes.find(c=>c.startsWith("OCR_REVIEW_GROUP:"))??"OCR_SOURCE_CONFLICT",t)}
            <Status value={row.status}/>
          </button>)}
        </div>}
        {current && <>
          <a className="review-group-link" href={href({name:"workbench",jobId:target.job,tab:"reviews",reviewId:current.id})}>
            {t("sourceQueue.link")} ↗
          </a>
          <ReviewPanel key={current.id} sourceTarget={scope} itemId={current.id} readOnly={!can("reviews:write")}
          onLocate={locate} onRefresh={rows.reload} onDone={()=>{rows.reload();refresh();}}/>
        </>}
      </>}
  </section>;
}
