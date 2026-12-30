import {useEffect,useRef,useState} from "react";
import {ApiError,assertSession,get,newKey,request,sessionGeneration} from "../api/client";
import type {Engine,JobResult,JobSummary} from "../api/types";
import {useI18n} from "../i18n";
import {waitForUploadSlot} from "../pages/serialUpload";
import {href} from "../router";
import {trialResult,type TrialResult} from "./trialResult";

interface Run {
  key:string;
  job?:string;
  result?:TrialResult;
  problem?:"unverified"|"failed"|"interrupted";
  code?:string;
}

function renderSample(){
  const digits=crypto.getRandomValues(new Uint32Array(1))[0]!%900000+100000;
  const lines=["合成样张","ADE-"+digits,"1286.50"];
  const canvas=document.createElement("canvas");
  canvas.width=900;
  canvas.height=340;
  const ctx=canvas.getContext("2d");
  if(!ctx)return null;
  ctx.fillStyle="white";
  ctx.fillRect(0,0,900,340);
  ctx.fillStyle="#172b40";
  ctx.font="58px sans-serif";
  lines.forEach((line,i)=>ctx.fillText(line,54,91+i*96));
  const url=canvas.toDataURL("image/png");
  const bytes=Uint8Array.from(atob(url.split(",")[1]!),c=>c.charCodeAt(0));
  return {lines,url,file:new File([bytes],"ocr-sample-"+digits+".png",{type:"image/png"})};
}

function sample(){
  try {return renderSample();} catch {return null;}
}

export function ModelTrial({models,blocked,selected,choose}:{
  models:Engine[];blocked:boolean;selected:string;choose:(id:string)=>void;
}){
  const {t}=useI18n();
  const [sheet,setSheet]=useState<ReturnType<typeof sample>>();
  const [runs,setRuns]=useState<Record<string,Run>>({});
  const [running,setRunning]=useState("");
  const lock=useRef<AbortController|null>(null);
  useEffect(()=>()=>lock.current?.abort(),[]);
  const run=async(engine:string)=>{
    if(!sheet||blocked||lock.current)return;
    const session=sessionGeneration();
    const ctl=new AbortController();
    lock.current=ctl;
    const signal=ctl.signal;
    const previous=runs[engine];
    // Reuse an unacknowledged upload. After receipt, only re-read the existing task.
    let current:Run=previous?.problem==="interrupted" ?
      {job:previous.job,key:previous.key} : {key:newKey("web-ocr-sample")};
    const show=(patch:Partial<Run>)=>{
      assertSession(session);
      if(signal.aborted)return;
      current={...current,...patch};
      const snapshot=current;
      setRuns(old=>({...old,[engine]:snapshot}));
    };
    setRunning(engine);
    try{
      show({});
      if(!current.job){
        const form=new FormData();
        form.set("file",sheet.file);
        form.set("options",JSON.stringify({engines:[engine],mode:"audit",repair:"off",fields:[]}));
        const {data}=await request<{job_id:string}>("POST","/api/v1/jobs",{form,signal,idempotencyKey:current.key});
        show({job:data.job_id});
      }
      const id=current.job;
      if(!id||!await waitForUploadSlot(id,signal)){
        show({problem:"interrupted"});
        return;
      }
      assertSession(session);
      const path="/api/v1/jobs/"+encodeURIComponent(id);
      const {data:job}=await get<JobSummary>(path,signal);
      if(job.job_id!==id||job.status!=="succeeded"){
        show({problem:"failed",code:job.error_code??job.status});
        return;
      }
      assertSession(session);
      const {data}=await get<JobResult>(path+"/result",signal);
      const result=trialResult(data,id,engine,sheet.lines);
      show(result?{result}:{problem:"unverified"});
    }catch(e){
      if(!signal.aborted&&sessionGeneration()===session)
        show({problem:"interrupted",code:e instanceof ApiError?e.code:undefined});
    }finally{
      lock.current=null;
      if(!signal.aborted)setRunning("");
    }
  };
  return <details className="panel model-setup model-trial" onToggle={e=>{
    if(e.currentTarget.open&&sheet===undefined)setSheet(sample());
  }}>
    <summary>{t("trial.title")}</summary>
    <p>{t("trial.help")}</p>
    {sheet===null&&<p role="alert">{t("trial.imageError")}</p>}
    {sheet&&<div className="trial-grid">
      <figure>
        <img src={sheet.url} alt={sheet.lines.join(" · ")}/>
        <figcaption>{t("trial.caption")}</figcaption>
        <button type="button" disabled={!!running||Object.values(runs).some(r=>r.problem==="interrupted")}
          onClick={()=>{setSheet(sample());setRuns({});}}>{t("trial.new")}</button>
      </figure>
      <div>{models.map(m=>{
        const row=runs[m.id];
        const active=running===m.id;
        const retry=row?.problem==="interrupted";
        return <section key={m.id} aria-label={m.name}>
          <header><strong>{m.name}</strong>
            <button type="button" disabled={blocked||!!running} onClick={()=>void run(m.id)}>
              {active?t("trial.running"):retry?t("trial.resume"):t("trial.submit")}
            </button>
          </header>
          <small>{m.id}</small>
          <div role="status">
            {active&&<p>{t(row?.job?"trial.wait":"trial.sending")}</p>}
            {row?.problem&&<p className="banner warn">{t(`trial.${row.problem}`)} {row.code}</p>}
            {row?.result&&<>
              <p className={row.result.exact?"banner info":"banner warn"}>{t(row.result.exact?"trial.exact":"trial.diff")}</p>
              <pre>{row.result.text}</pre>
              <button type="button" aria-pressed={selected===m.id} disabled={blocked||!!running||selected===m.id}
                onClick={()=>choose(m.id)}>{t(selected===m.id?"trial.selected":"trial.use")}</button>
            </>}
          </div>
          {row?.job&&<a href={href({name:"workbench",jobId:row.job,tab:"timeline"})}>{t("upload.open")} ↗</a>}
        </section>;
      })}</div>
    </div>}
  </details>;
}
