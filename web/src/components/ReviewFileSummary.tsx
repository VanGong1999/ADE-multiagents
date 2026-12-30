import {useRef, useState} from "react";
import {get, qs} from "../api/client";
import {reviewFocuses} from "../api/types";
import type {BatchReviewPage, ReviewFocus, ReviewKind, ReviewQueue} from "../api/types";
import {useI18n} from "../i18n";
import {ErrorBanner, Loading, useAsync} from "./common";
import {Icon} from "./Icon";

type FileTarget = {document_id:string;filename:string};
type Row = FileTarget & Pick<BatchReviewPage,"kinds"|"focuses"> & {revision:number;total:number};
type Summary = {files:Row[];file_count:number|null;review_count:number|null;next_document:string|null};
type Props = {
  batchId:string;queue:ReviewQueue;disabled:boolean;
  select:(file:FileTarget,kind:ReviewKind|"",focus:ReviewFocus|"")=>void;
};
const categories:ReviewKind[]=["missing","amount","conflict","page","field","other"];

export function ReviewFileSummary({batchId,queue,disabled,select}:Props){
  const {t}=useI18n();
  const ref=useRef<HTMLDialogElement>(null);
  const [open,setOpen]=useState(false);
  return <>
    <button type="button" className="primary" disabled={disabled} aria-haspopup="dialog"
      onClick={()=>{setOpen(true);ref.current?.showModal();}}>
      <Icon name="layers" size={15}/>{t("matrix.title")}
    </button>
    <dialog ref={ref} className="review-matrix" aria-label={t("matrix.title")}
      onKeyDown={e=>e.stopPropagation()} onClose={()=>setOpen(false)}>
      <header>
        <div><strong>{t("matrix.title")}</strong><span>{t(`inbox.${queue}`)}</span></div>
        <button type="button" aria-label={t("common.close")} className="icon-button"
          onClick={()=>ref.current?.close()}><Icon name="close" size={16}/></button>
      </header>
      {open&&<FileGrid batchId={batchId} queue={queue} disabled={disabled}
        select={(file,kind,focus)=>{ref.current?.close();select(file,kind,focus);}}/>}
    </dialog>
  </>;
}

function FileGrid({batchId,queue,disabled,select}:Props){
  const {t}=useI18n();
  const [pages,setPages]=useState<(string|null)[]>([null]);
  const [byField,setByField]=useState(false);
  const path=`/api/v1/batches/${batchId}/reviews/files`+qs({queue,after_document:pages.at(-1)});
  const request=useAsync(async signal=>({path,...(await get<Summary>(path,signal)).data}),[path]);
  const data=request.data?.path===path&&!request.error?request.data:null;
  const columns=byField?reviewFocuses.filter(key=>key==="field_conflict"||key==="format_issue"||
    data?.files.some(row=>row.focuses[key])):categories;
  const title=(key:ReviewFocus|ReviewKind)=>byField?t(`inbox.focus.${key as ReviewFocus}`):t(`inbox.${key as ReviewKind}`);
  return <>
    <div className="matrix-toolbar">
      <div>
        <button type="button" aria-pressed={!byField} onClick={()=>setByField(false)}>{t("matrix.byKind")}</button>
        <button type="button" aria-pressed={byField} onClick={()=>setByField(true)}>{t("matrix.byField")}</button>
      </div>
      {data&&data.file_count!=null&&data.review_count!=null&&<strong>{t("matrix.stats",{files:data.file_count,items:data.review_count})}</strong>}
    </div>
    <p>{t(byField?"matrix.helpField":"matrix.helpKind")}</p>
    {request.error?<ErrorBanner error={request.error} onRetry={request.reload}/>:!data?<Loading/>:data.files.length?
      <div className="matrix-scroll"><table style={{minWidth:Math.max(920,330+columns.length*100)}}>
        <thead><tr><th scope="col">{t("matrix.file")}</th><th scope="col">{t("matrix.total")}</th>
          {columns.map(key=><th scope="col" key={key}>{title(key)}</th>)}</tr></thead>
        <tbody>{data.files.map(row=><tr key={row.document_id}>
          <th scope="row"><button type="button" disabled={disabled} onClick={()=>select(row,"","")}>
            <span title={row.filename}>{row.filename}</span><small>{row.document_id.slice(-8)} · {t("workbench.revision",{n:row.revision})}</small>
          </button></th>
          <td><button type="button" disabled={disabled} aria-label={`${row.filename} · ${t("matrix.total")} · ${row.total}`}
            onClick={()=>select(row,"","")}>{row.total}</button></td>
          {columns.map(key=>{
            const focus=byField?key as ReviewFocus:"";
            const kind=byField?"":key as ReviewKind;
            const count=focus?row.focuses[focus]:kind?row.kinds[kind]:0;
            return <td key={key} data-metric={key} data-alert={["field_conflict","format_issue","missing","conflict","ocr_numbers","ocr_overlap","quantity_overlap"].includes(key)||kind==="amount"}>
              {count?<button type="button" disabled={disabled} aria-label={`${row.filename} · ${title(key)} · ${count}`}
                onClick={()=>select(row,kind,focus)}>{count}</button>:<span>0</span>}
            </td>;
          })}
        </tr>)}</tbody>
      </table></div>:<p role="status">{t("inbox.none")}</p>}
    <footer>
      <button type="button" disabled={request.loading||pages.length===1} onClick={()=>setPages(pages.slice(0,-1))}>{t("flow.previous")}</button>
      <span>{t("workbench.page",{n:pages.length})}</span>
      <button type="button" disabled={request.loading||!data?.next_document}
        onClick={()=>{if(data?.next_document)setPages([...pages,data.next_document]);}}>{t("flow.next")}</button>
    </footer>
  </>;
}
