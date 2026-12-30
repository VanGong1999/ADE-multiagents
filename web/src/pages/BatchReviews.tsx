import {useCallback,useState} from "react";
import {get,qs} from "../api/client";
import {reviewFocuses} from "../api/types";
import type {BatchReviewPage,BatchReviewRow,ReviewFocus,ReviewKind,ReviewQueue} from "../api/types";
import {Confirm,Empty,ErrorBanner,Loading,useAsync} from "../components/common";
import {Icon} from "../components/Icon";
import {ReviewNumberIndex} from "../components/ReviewNumberIndex";
import {ReviewPanel,type Locate} from "../components/ReviewPanel";
import {ReviewFileSummary} from "../components/ReviewFileSummary";
import {ReviewSource} from "../components/ReviewSource";
import {hasKey,useI18n} from "../i18n";
import {inboxReason,reviewReason,reviewTarget} from "../i18n/reviewReason";
import {href} from "../router";
import {useSession} from "../session";
import "../styles/inbox.css";

const queues:ReviewQueue[]=["pending","available","mine","second","arbitration","resolved"];
const kinds:ReviewKind[]=["amount","missing","conflict","page","field","other"];
const writable=new Set(["available","mine","reclaim"]);

export default function BatchReviews({batchId}:{batchId:string}){
  const {t}=useI18n();
  const {can}=useSession();
  const [queue,changeQueue]=useState<ReviewQueue>("pending");
  const [focus,setFocus]=useState<ReviewFocus|"">("");
  const [kind,changeKind]=useState<ReviewKind|"">("");
  const [file,filterFile]=useState<Pick<BatchReviewRow,"filename"|"document_id">|null>(null);
  const [cursors,page]=useState<(string|null)[]>([null]);
  const [selection,select]=useState<BatchReviewRow|null>(null);
  const [done,markDone]=useState(false);
  const [busy,lock]=useState(false);
  const [dirty,edit]=useState(false);
  const [attempt,ask]=useState<null|(()=>void)>(null);
  const [epoch,renew]=useState(0);
  const path=`/api/v1/batches/${batchId}/reviews`+qs({queue,focus:focus||undefined,kind:kind||undefined,
    document_id:file?.document_id,cursor:cursors.at(-1),limit:30});
  const target=(r:BatchReviewRow)=>{
    if(!r.target)return r.atom_id??r.id;
    const name=reviewTarget(r.target,t);
    const key=name==="amount"?"inbox.amountLabel":name==="subtotal"?"receipt.subtotal":name==="tax_amount"?"receipt.tax_amount":
      /^(invoice_code|issue_date)$/.test(name)?`inbox.focus.${name}`:name==="amount_ex_tax"?"inbox.focus.pre_tax":
      /^(invoice_no|receipt_no|total|tax_rate|tax)$/.test(name)?`inbox.${name}`:
      /^(contract_no|party_a|party_b|sign_date|signer)$/.test(name)?`study.${name}`:"";
    return hasKey(key)?t(key):name;
  };
  const request=useAsync(async signal=>({path,...(await get<BatchReviewPage>(path,signal)).data}),[path]);
  const data=request.data?.path===path&&request.data.batch_id===batchId&&!request.error?request.data:null;
  const rows=data?.reviews??[];
  const selected=selection??rows[0];
  const current=rows.find(row=>row.id===selected?.id);
  const active=current??selected;
  const counts=data?.counts;
  const unavailable=busy||request.loading;
  const onEdit=useCallback((working:boolean,draft:boolean)=>{lock(working);edit(draft);},[]);
  const leaving=(action:()=>void)=>{
    if(busy)return;
    const apply=()=>{
      edit(false);markDone(false);select(null);renew(n=>n+1);
      action();
    };
    if(dirty)ask(()=>apply);else apply();
  };
  const filter=(action:()=>void)=>leaving(()=>{page([null]);action();});
  const choose=(row:BatchReviewRow)=>leaving(()=>{select(row);});
  const next=rows.find(r=>r.id!==active?.id && writable.has(r.access));
  const goNext=()=>{
    if(next)choose(next);
    else if(data?.next_cursor)leaving(()=>page([...cursors,data.next_cursor]));
    else filter(()=>{changeQueue("available");changeKind("");setFocus("");filterFile(null);request.reload();});
  };
  return <div className="batch-inbox">
    <div className="page-heading">
      <div><h1>{t("inbox.title")} <small>· {batchId.slice(-8)}</small></h1>
        <p>{t("inbox.scope")}</p></div>
      <div className="toolbar">
        <ReviewFileSummary batchId={batchId} queue={queue} disabled={unavailable}
          select={(target,category,field)=>filter(()=>{filterFile(target);changeKind(category);setFocus(field);})}/>
        <a className="button" href={href({name:"jobs",batchId})}>{t("inbox.back")}</a>
        <button type="button" disabled={unavailable} onClick={()=>leaving(request.reload)}>
          <Icon name="refresh" size={14}/>{t("review.refresh")}
        </button>
      </div>
    </div>
    <div className="inbox-states">
      {queues.filter(q=>can("reviews:write")||!["mine","available"].includes(q)).map(q=>
        <button type="button" key={q} data-queue={q} disabled={busy} aria-pressed={q===queue}
          onClick={()=>{if(q!==queue)filter(()=>changeQueue(q));}}>
          {t(`inbox.${q}`)} <b>{counts?.[q]??"—"}</b>
        </button>)}
      <span>{counts&&t("inbox.files",{n:counts.files})}</span>
    </div>
    <ReviewNumberIndex key={batchId} batchId={batchId} index={data?.number_index}
      disabled={unavailable||dirty} refresh={request.reload}/>
    <div className="inbox-focuses" role="group" aria-label={t("inbox.focus")}>
      <strong>{t("inbox.focus")}</strong>
      <button type="button" disabled={busy} aria-pressed={!focus} data-focus="all"
        onClick={()=>filter(()=>{setFocus("");changeKind("");})}>{t("inbox.allFields")}</button>
      {reviewFocuses.filter(key=>key===focus||key==="field_conflict"||key==="format_issue"||data?.focuses[key]).map(key=>{
        const count=data?.focuses?.[key];
        return <button key={key} type="button" data-focus={key} aria-pressed={key===focus}
          disabled={busy||(!count&&key!==focus)} onClick={()=>filter(()=>{
            setFocus(key===focus?"":key);changeKind("");
          })}>
          {t(`inbox.focus.${key}`)} <b>{count??"—"}</b>
        </button>;
      })}
      <span>{t("inbox.focusHelp")}</span>
    </div>
    {request.error?<ErrorBanner error={request.error} onRetry={request.reload}/>:null}
    <div className="inbox-layout">
      <section className="inbox-list panel">
        <header>
          <select aria-label={t("inbox.filter")} value={kind} disabled={busy} onChange={e=>{
            const value=e.target.value as ReviewKind|"";
            filter(()=>changeKind(value));
          }}>
            <option value="">{t("inbox.all")}</option>
            {kinds.map(k=><option value={k} key={k}>{t(`inbox.${k}`)}{data?` (${data.kinds[k]})`:""}</option>)}
          </select>
          <b>{data?t("inbox.matches",{n:data.matched}):"—"}</b>
        </header>
        {file&&<button type="button" className="inbox-filter" disabled={busy} onClick={()=>filter(()=>filterFile(null))}>
          <span>{file.filename}</span> ×
        </button>}
        <div className="inbox-scroll" key={path}>
          {!data && request.loading && <Loading/>}
          {data&&!rows.length&&<Empty>{t("inbox.none")}</Empty>}
          {rows.map(r=><button type="button" className="inbox-entry" key={r.id}
            data-target={r.target} data-kind={r.kind} data-access={r.access} data-id={r.id}
            aria-pressed={active?.id===r.id} disabled={busy} onClick={()=>{if(r.id!==active?.id)choose(r);}}>
            <span><strong>{target(r)}</strong>
              <em>{r.stage==="initial" && r.kind==="field" && r.reason_codes.includes("FIELD_CONFLICT") ? t("inbox.focus.field_conflict") : t(`inbox.${r.stage==="initial"?r.kind:r.stage}`)}</em></span>
            <span title={r.filename}>{r.filename}</span>
            <small title={r.reason_codes.map(code=>reviewReason(code,t)).join(" · ")}>
              {r.indexed_number_conflict && focus!=="ocr_overlap"
                ? t("reviewReason.OCR_NUMBER_CONFLICT") : reviewReason(inboxReason(r.reason_codes,focus),t)}</small>
            {["other","independent","mine","reclaim","submitter"].includes(r.access)&&
              <b>{t(`inbox.${r.access==="other"?"held":r.access}`)}</b>}
          </button>)}
        </div>
        <footer>
          <button type="button" disabled={unavailable||cursors.length<2} onClick={()=>leaving(()=>page(cursors.slice(0,-1)))}>{t("flow.previous")}</button>
          <span>{t("workbench.page",{n:cursors.length})}</span>
          <button type="button" disabled={unavailable||!data?.next_cursor}
            onClick={()=>leaving(()=>page([...cursors,data!.next_cursor]))}>{t("flow.next")}</button>
        </footer>
      </section>
      {active&&data?<div className="panel inbox-work">
        <header>
          <strong title={active.filename}>{active.filename} · {target(active)}</strong>
          <span>{t("workbench.revision",{n:active.revision})}</span>
          {!file&&<button type="button" className="link" disabled={busy} onClick={()=>filter(()=>filterFile(active))}>{t("inbox.single")}</button>}
          <a href={href({name:"workbench",jobId:active.job_id,tab:"reviews"})}>{t("review.openWorkbench")} ↗</a>
        </header>
        {done&&<div className="inbox-done" role="status"><strong>{t("review.decided")}</strong>
          <button type="button" className="primary" disabled={unavailable} onClick={goNext}>
            {t(next?"inbox.next":data.next_cursor?"flow.next":"inbox.available")} →
          </button>
        </div>}
        <ReviewWorkspace key={active.id+":"+epoch} row={active} onEdit={onEdit} done={done}
          onDone={()=>{select(active);markDone(true);request.reload();}}
          onClaim={()=>{select(active);request.reload();}}/>
      </div>:<div className="panel inbox-empty">
        {request.loading?<Loading/>:data?<><Icon name="reviews" size={30}/><h2>{t("inbox.none")}</h2>
          <p>{t(counts?.pending?"inbox.filtered":"inbox.noPending")}</p>
          <button type="button" onClick={()=>filter(()=>{changeQueue("pending");changeKind("");setFocus("");filterFile(null);})}>
            {t("inbox.reset")}
          </button></>:null}
      </div>}
    </div>
    <Confirm open={!!attempt} onClose={()=>ask(null)} message={t("inbox.unsaved")} onConfirm={()=>{attempt?.();ask(null);}}/>
  </div>;
}

function ReviewWorkspace({row,onEdit,onClaim,onDone,done}:{row:BatchReviewRow;onEdit:(busy:boolean,dirty:boolean)=>void;
  onClaim:()=>void;onDone:()=>void;done:boolean}){
  const {t}=useI18n();
  const [hit,show]=useState<Locate|null>(null);
  const clear=useCallback(()=>show(null),[]);
  return <div className="inbox-workspace">
    <section className="inbox-image">
      <header><strong>{t("review.sourceImage")}</strong><span>{row.kind==="field" && row.reason_codes.includes("FIELD_CONFLICT") ? t("inbox.focus.field_conflict") : t(`inbox.${row.kind}`)}</span></header>
      {hit?<ReviewSource key={hit.pageIndex} documentId={row.document_id} revision={row.revision}
        hit={{page_index:hit.pageIndex,polygon:hit.polygon,atom_id:hit.atomId}}/>:
        <div className="inbox-empty">
          <Icon name="search" size={28}/><p>{t("inbox.preview")}</p>
          <a href={href({name:"workbench",jobId:row.job_id})}>{t("review.openWorkbench")} ↗</a>
        </div>}
    </section>
    <div className="inbox-actions">
      {!done&&!writable.has(row.access)&&row.access!=="resolved"&&
        <div className="banner info">{t(`inbox.${row.access==="other"?"held":row.access}`)}</div>}
      <ReviewPanel itemId={row.id} onEdit={onEdit} onClear={clear} onLocate={show} readOnly={!writable.has(row.access)||done}
        onClaimChange={onClaim} onDone={onDone}/>
    </div>
  </div>;
}
