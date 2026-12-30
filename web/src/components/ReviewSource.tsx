import { useEffect, useRef, useState } from "react";

import { artifactUrl, get, releaseBlob } from "../api/client";
import type { EvidenceReceipt, Page } from "../api/types";
import { useI18n } from "../i18n";
import { focusBox, moveBox, scaleBox, type Box } from "./sourceView";
import { DeskewCompare } from "./DeskewCompare";
import { Empty, ErrorBanner, Loading, useAsync } from "./common";

type Hit = Pick<EvidenceReceipt["hits"][number],"page_index"|"polygon"|"atom_id">;

export function SourceImage({ page, hit }: { page: Page; hit: Hit }) {
  const { t } = useI18n();
  const [src, setSrc] = useState("");
  const [error, setError] = useState<unknown>(null);

  const id = page.render_artifact_id;
  useEffect(() => {
    if (!id) return;
    const ctl = new AbortController();
    let url: string | null = null;
    artifactUrl(id, ctl.signal).then(value => {
      url = value;
      if (ctl.signal.aborted) releaseBlob(value);
      else setSrc(value);
    }, err => { if (!ctl.signal.aborted) setError(err); });
    return () => { ctl.abort(); if (url) releaseBlob(url); };
  }, [id]);
  if (!id) return <Empty>{t("workbench.failedPage")}</Empty>;
  if (error) return <ErrorBanner error={error}/>;
  if (!src) return <Loading/>;
  return <SourceViewport key={JSON.stringify([hit.atom_id,hit.polygon])} src={src} page={page} hit={hit}/>;
}

function SourceViewport({src,page,hit}:{src:string;page:Page;hit:Hit}){
  const { t }=useI18n();
  const poly=hit.polygon??[];
  const {width_px:width,height_px:height}=page;
  const full:Box=[0,0,width,height];
  const focus=focusBox(width,height,poly);
  const [box,setBox]=useState<Box>(focus);
  const whole=box[2]===width && box[3]===height;
  const drag=useRef<{id:number;x:number;y:number;box:Box;scale:number}|null>(null);
  const zoom=(factor:number)=>setBox(prev=>scaleBox(full,prev,factor));
  const reset=()=>setBox(focus);
  const arrows:Record<string,[number,number]>={ArrowLeft:[-1,0],ArrowRight:[1,0],ArrowUp:[0,-1],ArrowDown:[0,1]};
  return <figure className="review-source">
    <figcaption>{t("workbench.page", { n: hit.page_index + 1 })}
      {(page.deskew?.recovery_artifact_id||page.deskew?.original_artifact_id)&&
        <DeskewCompare page={page} editable={false} highlights={poly.length?[{atomId:hit.atom_id,polygon:poly}]:[]}/>}
      <span className="review-zoom">
        <button type="button" aria-label={t("review.zoomOut")} disabled={whole} onClick={()=>zoom(1.5)}>−</button>
        <button type="button" aria-label={t("review.zoomIn")} disabled={Math.max(box[2],box[3])<=32} onClick={()=>zoom(1/1.5)}>+</button>
        {poly.length>0 && <button type="button" onClick={reset}>{t("review.crop")}</button>}
        <button type="button" disabled={whole} onClick={()=>setBox(full)}>{t("review.whole")}</button>
      </span>
    </figcaption>
    <svg viewBox={box.join(" ")} role="img" aria-label={t("review.sourceImage")} tabIndex={0}
      data-pan={!whole} onKeyDown={event=>{
        if(event.altKey || event.ctrlKey || event.metaKey) return;
        const delta=arrows[event.key];
        if(delta)setBox(moveBox(full,box,delta[0]*box[2]/5,delta[1]*box[3]/5));
        else if(event.key==="+" || event.key==="=")zoom(1/1.5);
        else if(event.key==="-")zoom(1.5);
        else if(event.key==="Home")reset();
        else return;
        event.preventDefault();
        event.stopPropagation();
      }} onDoubleClick={event=>{
        const matrix=event.currentTarget.getScreenCTM();
        if(!matrix)return;
        const pt=new DOMPoint(event.clientX,event.clientY).matrixTransform(matrix.inverse());
        setBox(scaleBox(full,box,0.5,[pt.x,pt.y]));
      }} onPointerDown={event=>{
        if(whole || !event.isPrimary || event.button!==0)return;
        const scale=event.currentTarget.getScreenCTM()?.a;
        if(!scale)return;
        event.currentTarget.setPointerCapture(event.pointerId);
        drag.current={id:event.pointerId,x:event.clientX,y:event.clientY,box,scale};
      }} onPointerMove={event=>{
        const d=drag.current;
        if(d?.id===event.pointerId)setBox(moveBox(full,d.box,(d.x-event.clientX)/d.scale,(d.y-event.clientY)/d.scale));
      }} onLostPointerCapture={()=>{drag.current=null;}}>
      <image href={src} width={width} height={height}/>
      {poly.length > 0 && <polygon points={poly.map(p => p.join(",")).join(" ")}
        fill="none" stroke="#b45309" strokeWidth="2" vectorEffect="non-scaling-stroke"/>}
    </svg>
    <small className="meta">{t("review.panHint")}</small>
  </figure>;
}

export function ReviewSource({ documentId, revision, hit }: { documentId: string; revision: number; hit: Hit }) {
  const path = `/api/v1/documents/${encodeURIComponent(documentId)}/pages/${hit.page_index}?revision=${revision}`;
  const page = useAsync(signal => get<{ page: Page }>(path, signal).then(r => r.data.page), [path]);
  if (page.error) return <ErrorBanner error={page.error} onRetry={page.reload}/>;
  if (page.loading || !page.data) return <Loading/>;
  return <SourceImage key={page.data.render_artifact_id} page={page.data} hit={hit}/>;
}
