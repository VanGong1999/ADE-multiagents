import {useEffect,useRef,useState} from "react";

import {post} from "../api/client";
import type {BatchReviewPage} from "../api/types";
import {useI18n} from "../i18n";
import {useSession} from "../session";
import {ErrorBanner} from "./common";

type Props = {
  batchId:string;
  index?:BatchReviewPage["number_index"];
  disabled:boolean;
  refresh:()=>void;
};
type Result = {processed_groups:number;matched_groups:number;next_document:string|null};

export function ReviewNumberIndex({batchId,index,disabled,refresh}:Props) {
  const {t}=useI18n();
  const {can}=useSession();
  const [progress,setProgress]=useState<{total:number;done:number;matches:number;active:boolean}|null>(null);
  const [error,setError]=useState<unknown>(null);
  const pause=useRef(false);
  const [pausing,setPausing]=useState(false);
  const running=useRef<AbortController|null>(null);
  useEffect(()=>()=>{running.current?.abort();running.current=null;},[]);
  const start=async()=>{
    if(disabled||running.current||!index?.next_document)return;
    const ctl=new AbortController();
    running.current=ctl;
    pause.current=false;
    setPausing(false);
    setError(null);
    const state={total:index.pending_files,done:0,matches:0,active:true};
    setProgress({...state});
    let id:string|null=index.next_document;
    try {
      // The server commits each document independently. Never infer continuation from local order.
      for(let i=0;i<state.total && id && !pause.current && !ctl.signal.aborted;i++){
        const response=await post<Result>(
          `/api/v1/batches/${batchId}/reviews/number-index/${encodeURIComponent(id)}`,{}, {signal:ctl.signal});
        if(ctl.signal.aborted)return;
        const data:Result=response.data;
        if(data.processed_groups)state.done++;
        state.matches+=data.matched_groups;
        setProgress({...state});
        id=data.next_document;
      }
    }catch(e){
      if(!ctl.signal.aborted)setError(e);
    }finally{
      if(running.current===ctl){
        running.current=null;
        setProgress({...state,active:false});
        refresh();
      }
    }
  };
  if(!index?.pending_files&&!index?.unavailable_groups&&!progress)return null;
  const allowed=can("reviews:write")&&can("evidence:sensitive");
  return <section className="number-index" aria-label={t("index.title")}>
    <div role="status">
      {progress && <strong>{t("index.progress",{done:progress.done,total:progress.total,n:progress.matches})}</strong>}
      {progress?.active ? <progress value={progress.done} max={progress.total}/> :
        !!index?.pending_files && <span>{t(allowed?"index.help":"index.reader",{n:index.pending_files})}</span>}
      {!!index?.unavailable_groups && <span>{t("index.unavailable",{n:index.unavailable_groups})}</span>}
    </div>
    {progress?.active ?
      <button type="button" disabled={pausing} onClick={()=>{pause.current=true;setPausing(true);}}>
        {t(pausing?"index.pausing":"index.pause")}</button> :
      allowed&&!!index?.pending_files&&<button type="button" disabled={disabled} onClick={()=>void start()}>{t("index.start")}</button>}
    {error!=null&&<ErrorBanner error={error}/>}
  </section>;
}
