import {useLayoutEffect,useRef,useState} from "react";
import type {Point} from "../api/types";
import {useI18n} from "../i18n";
import {Icon} from "./Icon";

export function evidenceCrop(polygon:Point[], width:number, height:number, surroundings=false) {
  if (polygon.length < 3 || !width || !height) return null;
  let left=width,right=0,top=height,bottom=0;
  for (const [x,y] of polygon) {
    if (!Number.isFinite(x) || !Number.isFinite(y)) return null;
    left=Math.min(left,x);
    right=Math.max(right,x);
    top=Math.min(top,y);
    bottom=Math.max(bottom,y);
  }
  left=Math.max(0,Math.floor(left));
  right=Math.min(width,Math.ceil(right));
  top=Math.max(0,Math.floor(top));
  bottom=Math.min(height,Math.ceil(bottom));
  if (left>=right || top>=bottom) return null;
  const pad=Math.max(8,Math.min(bottom-top,120));
  // Keep the neighboring label, sign and currency visible even for a tight word box.
  // Show the handwriting area beside and below a signature label. The
  // evidence polygon and its transcript always stay on the original line.
  if (surroundings) {
    const x=Math.max(0,left-4*pad), y=Math.max(0,top-2*pad);
    return {x,y,w:Math.min(width,right+12*pad)-x,h:Math.min(height,bottom+3*pad)-y,left,right};
  }
  const x=Math.max(0,left-3*pad);
  const y=Math.max(0,top-Math.ceil(pad/2));
  return {x,y,w:Math.min(width,right+2*pad)-x,h:Math.min(height,bottom+Math.ceil(pad/2))-y,left,right};
}

export function EvidenceLens({image,polygon,transcript,page,close,showSurroundings=false}:{
  showSurroundings?:boolean; image:HTMLImageElement; polygon:Point[]; transcript?:string|null; page:number; close:()=>void;
}) {
  const {t}=useI18n();
  const canvas=useRef<HTMLCanvasElement>(null);
  const [enlarged,setEnlarged]=useState(false);
  const [wide,setWide]=useState(showSurroundings);
  const [available,setAvailable]=useState(0);
  useLayoutEffect(()=>{
    const box=canvas.current?.parentElement;
    if (!box) return;
    const resize=()=>setAvailable(box.clientWidth);
    resize();
    const observer=new ResizeObserver(resize);
    observer.observe(box);
    return ()=>observer.disconnect();
  },[!!polygon.length]);
  const region=evidenceCrop(polygon,image.naturalWidth,image.naturalHeight,wide);
  useLayoutEffect(()=>{
    const el=canvas.current;
    const context=el?.getContext("2d");
    if (!el || !context || !region) return;
    const {x,y,w,h,left,right}=region;
    const fit=Math.min(3,Math.max(1,available)/w,156/h);
    const factor=enlarged ? Math.min(4096/w,420/h,fit*2) : fit;
    el.width=Math.ceil(w*factor);
    el.height=Math.ceil(h*factor);
    context.imageSmoothingEnabled=factor<1;
    context.drawImage(image,x,y,w,h,0,0,el.width,el.height);
    context.fillStyle="#00695c";
    for (const edge of [left,right]) {
      const line=Math.min(el.width-2,Math.max(0,Math.round((edge-x)*el.width/w)-1));
      context.fillRect(line,0,2,6);
      context.fillRect(line,el.height-6,2,6);
    }
    const box=el.parentElement;
    if (box) {
      box.scrollLeft=(left+right-2*x)*el.width/(2*w)-box.clientWidth/2;
      box.scrollTop=(el.height-box.clientHeight)/2;
    }
  },[image,polygon,available,enlarged,wide]);
  if (!region) return null;
  return <section className="evidence-lens" aria-label={t("lens.title")}>
    <header>
      <strong>{t("lens.title")}</strong>
      <span>{t("workbench.page",{n:page+1})} · {t("lens.orientation")}</span>
      <button type="button" aria-pressed={wide} onClick={()=>setWide(!wide)}>
        {t("lens.surroundings")}
      </button>
      <button type="button" aria-pressed={enlarged} onClick={()=>setEnlarged(!enlarged)}>
        {t(enlarged?"lens.fit":"lens.more")}
      </button>
      <button type="button" className="icon-button" aria-label={t("common.close")} onClick={close}><Icon name="close" size={15}/></button>
    </header>
    <div className="lens-pixels" tabIndex={0} role="region" aria-label={t("lens.pixels")}>
      <canvas ref={canvas} role="img" aria-label={t("lens.pixels")}/>
    </div>
    {wide && <small>{t("lens.boundary")}</small>}
    <footer>{transcript ? <><span>{t("lens.text")}</span><code>{transcript}</code></> : t("lens.empty")}</footer>
  </section>;
}
