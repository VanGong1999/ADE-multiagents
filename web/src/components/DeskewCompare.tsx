import {RecoverySteps} from "./RecoverySteps";
import {createPortal} from "react-dom";
import {useEffect,useRef,useState} from "react";
import {artifactUrl,newKey,post,releaseBlob} from "../api/client";
import type {Page,Point} from "../api/types";
import {useI18n} from "../i18n";
import {go} from "../router";
import {ErrorBanner} from "./common";
import type {Highlight} from "./PageCanvas";
import "../styles/deskew.css";

type Props={page:Page;highlights:Highlight[]} & (
  {jobId:string;editable:boolean;blocked:boolean} |
  {jobId?:never;editable:false;blocked?:never}
);

export function DeskewCompare(props:Props){
  const {t}=useI18n();
  const [open,setOpen]=useState(false);
  const angle=props.page.deskew?.angle_ccw;
  if(!props.editable&&!props.page.deskew)return null;
  return <>
    <button type="button" className="deskew-trigger" aria-haspopup="dialog" onClick={()=>setOpen(true)}>
      {t(props.page.deskew?.recovery?"scanRecovery.title":"scan.title")}{angle?" · "+Math.abs(angle)+"°":""}
    </button>
    {open&&<Compare {...props} dismiss={()=>setOpen(false)}/>}
  </>;
}

function Compare({page,jobId,highlights,editable,blocked,dismiss}:Props&{dismiss:()=>void}){
  const {t}=useI18n();
  const dialog=useRef<HTMLDialogElement>(null);
  const [busy,setBusy]=useState(false);
  const [error,fail]=useState<unknown>(null);
  const ctl=useRef<AbortController|null>(null);
  const keys=useRef<Record<string,string>>({});
  const report=page.deskew;
  const angle=report?.angle_ccw??0;
  const recovery=report?.recovery;
  const upgrade=recovery?.method==="scan-recovery-v1"||recovery?.method==="scan-recovery-v2"||recovery?.method==="scan-recovery-v3"||recovery?.method==="scan-recovery-v4";
  const before=report?.original_artifact_id??(report?.recovery_artifact_id?page.render_artifact_id:null);
  const after=report?.recovery_artifact_id??page.render_artifact_id;
  useEffect(()=>{
    const el=dialog.current!;
    el.showModal();
    return ()=>{el.close();ctl.current?.abort();};
  },[]);
  const submit=async(repair=false)=>{
    if(ctl.current||!editable||!jobId||blocked)return;
    const c=new AbortController();
    ctl.current=c;
    setBusy(true);
    fail(null);
    const key=keys.current[String(repair)]??=newKey("deskew");
    try{
      const {data}=await post<{job_id:string}>(`/api/v1/jobs/${encodeURIComponent(jobId)}/deskew`,
        {enabled:repair||!report,scan_recovery:repair},{idempotencyKey:key,signal:c.signal});
      if(!c.signal.aborted)go({name:"workbench",jobId:data.job_id,tab:"timeline"});
    }catch(e){if(!c.signal.aborted)fail(e);}
    finally{ctl.current=null;if(!c.signal.aborted)setBusy(false);}
  };
  return createPortal(<dialog className="scan-compare" ref={dialog} aria-labelledby="scan-title"
    onCancel={e=>{e.preventDefault();if(!busy)dismiss();}}>
    <header>
      <strong id="scan-title">{t(recovery?"scanRecovery.title":"scan.title")} · {t("workbench.page",{n:page.page_index+1})}</strong>
      {!!angle&&<><b>{t(angle>0?"scan.ccw":"scan.cw",{n:Math.abs(angle)})}</b>
        <span>{t("scan.error",{n:Math.abs(report!.residual!)})}</span></>}
      <button type="button" disabled={busy} onClick={dismiss}>{t("scan.close")} ×</button>
    </header>
    {recovery&&<div className="recovery-status">
      <RecoverySteps report={report!}/>
      {recovery.ringing!=null&&<span>{t("scanRecovery.stats",{v:recovery.support!,r:(100*recovery.ringing).toFixed(2)})}</span>}
      {report?.recovery_artifact_id&&<span>{t("scanRecovery.check")}</span>}
    </div>}
    {before && after
      ? <Pair page={page} highlights={highlights} before={before} after={after}/>
      : <p>{report?t(`scan.${report.reason}`):t("scan.help")}</p>}
    {report && report.grids>0 && <p>{t("scan.grid",{n:report.grids})}</p>}
    {error?<ErrorBanner error={error}/>:null}
    {editable&&<footer>
      <span>{t(blocked?"script.turns":"scan.note")}</span>
      {(!recovery||upgrade)&&<button type="button" className="scan-recover" title={t("scanRecovery.help")} disabled={busy||blocked}
        onClick={()=>void submit(true)}>{t(upgrade?"scanRecovery.upgrade":"scanRecovery.on")}</button>}
      <button type="button" className="primary" disabled={busy||blocked} onClick={()=>void submit()}>
        {t(recovery?"scanRecovery.off":report?"scan.off":"scan.on")}
      </button>
    </footer>}
  </dialog>,document.body);
}

function mapPoint(matrix:number[][]|null,[x,y]:Point):Point{
  if(!matrix)return [x,y];
  const axis=(r:number[])=>x*r[0]!+y*r[1]!+r[2]!;
  return [axis(matrix[0]!),axis(matrix[1]!)];
}

function Pair({page,highlights,before,after}:Pick<Props,"page"|"highlights">&{before:string;after:string}){
  const {t}=useI18n();
  const [aligned,setAligned]=useState(false);
  const reference=page.deskew?.original_artifact_id && page.deskew.recovery_artifact_id && page.render_artifact_id;
  const left=aligned && reference ? reference : before;
  const [loaded,setLoaded]=useState<{left:string;after:string;urls:string[]}>();
  const urls=loaded?.left===left && loaded.after===after ? loaded.urls : [];
  const [retry,reload]=useState(0);
  const [error,fail]=useState<unknown>(null);
  const [index,select]=useState(0);
  const [zoom,setZoom]=useState(false);
  useEffect(()=>{
    const c=new AbortController();
    const images:string[]=[];
    fail(null);
    setLoaded(undefined);
    void (async()=>{
      try{
        for(const id of [left,after]){
          const url=await artifactUrl(id,c.signal);
          if(c.signal.aborted){releaseBlob(url);return;}
          images.push(url);
        }
        setLoaded({left,after,urls:images});
      }catch(e){if(!c.signal.aborted)fail(e);}
    })();
    return ()=>{c.abort();images.forEach(releaseBlob);};
  },[left,after,retry]);
  const switcher=reference && <div className="scan-reference" role="group" aria-label={t("scanRecovery.reference")}>
    <span>{t("scanRecovery.reference")}</span>
    <button type="button" aria-pressed={!aligned} onClick={()=>{fail(null);setAligned(false);}}>{t("scanRecovery.raw")}</button>
    <button type="button" aria-pressed={aligned} onClick={()=>{fail(null);setAligned(true);}}>{t("scanRecovery.aligned")}</button>
  </div>;
  if(error)return <>{switcher}<ErrorBanner error={error}/><button onClick={()=>reload(retry+1)}>{t("scan.retry")}</button></>;
  if(!urls.length)return <>{switcher}<p role="status">{t("scan.loading")}</p></>;
  const report=page.deskew!;
  const sameGrid=Boolean(aligned && reference);
  const matrix=sameGrid?null:report.render_to_source;
  const lines=page.atoms.filter(a=>a.kind==="line"&&a.polygon?.length&&a.text)
    .sort((a,b)=>(a.reading_order??0)-(b.reading_order??0)).slice(0,500);
  const choices=lines.map(a=>({label:a.text!.slice(0,96),polygons:[a.polygon!]}));
  const active=highlights.map(h=>h.polygon).filter(p=>p.length);
  if(active.length)choices.unshift({label:t("scan.selected"),polygons:active});
  const patch=report.recovery?.contrast;
  const nearby:number[]=[];
  // Seal bounds live on the upright scan. OCR line boxes use the deskewed grid.
  // A box overlap is a navigation hint only, never proof of obscured text.
  if(patch&&(!report.angle_ccw||report.source_to_render)){
    const {x,y,width,height}=patch;
    const corners:Point[]=[[x,y],[x+width,y],[x+width,y+height],[x,y+height]];
    const offset=active.length?1:0;
    lines.forEach((a,i)=>{
      const points=a.polygon!.map(p=>mapPoint(report.render_to_source,p));
      if(points.some(([u])=>u>x)&&points.some(([u])=>u<x+width)&&
        points.some(([,v])=>v>y)&&points.some(([,v])=>v<y+height))nearby.push(i+offset);
    });
    choices.push({label:t("scanRecovery.sealBox"),polygons:[corners.map(p=>mapPoint(report.source_to_render??null,p))]});
  }
  const chosen=choices[index]?.polygons??[];
  const sealIndex=choices.length-1;
  const inspect=(i:number)=>{select(i);setZoom(true);};
  return <>
    <div className="scan-tools">
    {switcher}
    {choices.length>0&&<div className="scan-controls">
      <label htmlFor="scan-line">{t("scan.row")}</label>
      <select id="scan-line" value={index} onChange={e=>select(Number(e.target.value))}>
        {choices.map(({label},i)=><option key={i} value={i}>{label}</option>)}
      </select>
      <button type="button" aria-pressed={zoom} onClick={()=>setZoom(!zoom)}>{t(zoom?"scan.fit":"scan.focus")}</button>
    </div>}
    </div>
    {patch&&(!report.angle_ccw||report.source_to_render)&&<div className="scan-seal" role="group" aria-label={t("scanRecovery.local")}>
      <button type="button" aria-pressed={zoom&&index===sealIndex} onClick={()=>inspect(sealIndex)}>{t("scanRecovery.local")}</button>
      <span title={t("scanRecovery.sealHint")}>{t("scanRecovery.near",{n:nearby.length})}</span>
      <div>{nearby.map(i=><button type="button" key={i} aria-pressed={zoom&&index===i}
        title={choices[i]!.label} onClick={()=>inspect(i)}>{choices[i]!.label}</button>)}</div>
    </div>}
    <div className="scan-pair">
      <Sheet label={t(sameGrid?"scanRecovery.alignedRef":report.recovery_artifact_id?"scanRecovery.before":"scan.before")} url={urls[0]!} w={sameGrid?page.width_px:report.width} h={sameGrid?page.height_px:report.height} zoom={zoom}
        polygons={chosen.map(p=>p.map(q=>mapPoint(matrix,q)))}/>
      <Sheet label={t(report.recovery_artifact_id?"scanRecovery.after":"scan.after")} url={urls[1]!} w={page.width_px} h={page.height_px} zoom={zoom} polygons={chosen}/>
    </div>
  </>;
}

function Sheet({label,url,w,h,zoom,polygons}:{label:string;url:string;w:number;h:number;zoom:boolean;polygons:Point[][]}){
  let frame=[0,0,w,h];
  if(zoom&&polygons.length){
    const bounds=polygons.flat().reduce<[number,number,number,number]>(([l,t,r,b],[x,y])=>[Math.min(l,x),Math.min(t,y),Math.max(r,x),Math.max(b,y)],
      [w,h,0,0] as [number,number,number,number]);
    const [l,t,r,b]=bounds;
    const width=Math.max(300,(r-l)*1.18);
    const height=Math.max(width*.55,(b-t)*1.2);
    frame=[(l+r-width)/2,(t+b-height)/2,width,height];
  }
  return <figure><figcaption>{label}<span>{w} × {h} px</span></figcaption>
    <svg role="img" aria-label={label} viewBox={frame.join(" ")}>
      <image href={url} width={w} height={h}/>
      {polygons.map((p,i)=><polygon key={i} points={p.map(pt=>pt.join(",")).join(" ")} vectorEffect="non-scaling-stroke"/>)}
    </svg>
  </figure>;
}
