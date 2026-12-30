import {validBodyRules,type BodyRule} from "./bodyRules";
import type { Me } from "../api/types";
import type { TextLayer } from "./uploadEngine";

export interface UploadSettings {
  mode:"balanced"|"fast"|"accurate"|"audit";
  engine:string;
  duo:string[]|null;
  schema:string;
  bodyRules?:BodyRule[];
  languages:string;
  resolution:string;
  pairDpi:string;
  orientation:boolean;
  deskew:boolean;
  recovery:boolean;
  serial:boolean;
  skipRepair?:boolean;
  parallelPages?:boolean;
  textLayer?:TextLayer;
}

export interface UploadItem {
  key:string;
  stamp:string;
  confirmed:boolean;
  schemaChoice:string|null;
  languageChoice:string|null;
  engineChoice?:string;
  dpiChoice?:string;
  textLayer?:TextLayer;
}
export interface UploadDraft {
  created:number;
  batch:string;
  settings:UploadSettings;
  items:UploadItem[];
}
export interface Receipt {
  job_id:string;
  document_id:string;
  filename:string;
  size:number;
}
export interface Receipts {batch_id:string;items:(Receipt|null)[]}

const engine=/^(E0[1-9]|E10|FIXTURE|X_[a-z][a-z0-9_]{0,15}_[a-f0-9]{12})$/;
const schema=/^(registry:)?[A-Za-z0-9_-]{0,80}$/;
const language=["auto","eng","chi_sim","chi_sim+eng"];
const layer=[undefined,"profile","auto","verify","off"];
const dpi=["200","250","300","400"];
const validString=(s:unknown,pattern:RegExp)=>typeof s==="string"&&pattern.test(s);

export function parseDraft(raw:string|null,now=Date.now()):UploadDraft|null {
  if(!raw||raw.length>32768)return null;
  try{
    const draft=JSON.parse(raw) as UploadDraft;
    const {created,batch,settings:s,items}=draft;
    if(!Number.isSafeInteger(created)||now<created||now-created>=86400000||
      !validString(batch,/^upload-group-[a-f0-9]{24}$/)||!Array.isArray(items)||items.length<1||items.length>20||
      !["balanced","fast","accurate","audit"].includes(s.mode)||!language.includes(s.languages)||
      (s.schema==="body" ? !validBodyRules(s.bodyRules) : s.bodyRules!==undefined)||
      !layer.includes(s.textLayer)||!validString(s.schema,schema)||
      !["auto","adaptive",...dpi].includes(s.resolution)||!["120",...dpi].includes(s.pairDpi)||
      (s.parallelPages!==undefined && typeof s.parallelPages!=="boolean")||
      (s.skipRepair!==undefined && typeof s.skipRepair!=="boolean")||
      ![s.deskew,s.recovery,s.orientation,s.serial].every(v=>typeof v==="boolean")||
      (!["","duo","dynamic","multi","pair","mobile-glm"].includes(s.engine)&&!validString(s.engine,engine))||
      (s.engine==="duo" ? (!Array.isArray(s.duo)||s.duo.length!==2||new Set(s.duo).size!==2||
        !s.duo.every(v=>validString(v,engine))) : s.duo!==null))return null;
    if(new Set(items.map(i=>i.key)).size!==items.length)return null;
    for(const i of items){
      if(!validString(i.key,/^web-upload-[a-f0-9]{24}$/)||!validString(i.stamp,/^[a-f0-9]{64}$/)||
        typeof i.confirmed!=="boolean"||!layer.includes(i.textLayer)||
        (i.schemaChoice==="body" || (i.schemaChoice!==null&&!validString(i.schemaChoice,schema)))||
        (i.languageChoice!==null&&!language.includes(i.languageChoice))||
        (i.engineChoice!==undefined&&!validString(i.engineChoice,engine))||
        (i.dpiChoice!==undefined&&!dpi.includes(i.dpiChoice)))return null;
    }
    return draft;
  }catch{return null;}
}

function scope(me:Me){
  return "ocr.upload.v1:"+JSON.stringify([me.tenant_id,me.workspace_id,me.principal_id]);
}

export function readDraft(me:Me|null){
  if(!me)return null;
  try{
    const draft=parseDraft(sessionStorage.getItem(scope(me)));
    if(!draft)sessionStorage.removeItem(scope(me));
    return draft;
  }catch{return null;}
}

export function saveDraft(me:Me,draft:UploadDraft|null){
  try{
    if(!draft){sessionStorage.removeItem(scope(me));return true;}
    const text=JSON.stringify(draft);
    if(!parseDraft(text))return false;
    sessionStorage.setItem(scope(me),text);
    return true;
  }catch{return false;}
}

// A private batch salt, filename and ordered chunk hashes. Never persist filenames or original bytes.
export async function fileStamp(file:File,batch:string,signal:AbortSignal){
  const step=1024*1024;
  if(!file.size||file.size>100*step)throw Error("size");
  const bytes=[...new TextEncoder().encode(JSON.stringify([batch,file.name,file.size]))];
  for(let offset=0;offset<file.size;offset+=step){
    signal.throwIfAborted();
    const part=await file.slice(offset,offset+step).arrayBuffer();
    if(part.byteLength!==Math.min(step,file.size-offset))throw Error("short read");
    bytes.push(...new Uint8Array(await crypto.subtle.digest("SHA-256",part)));
  }
  const digest=await crypto.subtle.digest("SHA-256",new Uint8Array(bytes));
  return Array.from(new Uint8Array(digest),v=>v.toString(16).padStart(2,"0")).join("");
}

// Once a receipt is visible, never turn it back into a pending upload after a stale response.
export function validReceipts(draft:UploadDraft,next:Receipts,prior:Receipts|null){
  if(!next?.batch_id||!Array.isArray(next.items)||next.items.length!==draft.items.length||
     (prior&&prior.batch_id!==next.batch_id))return false;
  const jobs=new Set<string>(),docs=new Set<string>();
  return draft.items.every((item,index)=>{
    const current=next.items[index],known=prior?.items[index];
    if(current===null)return !item.confirmed&&!known;
    if(!current?.job_id||!current.document_id||!current.filename||!Number.isSafeInteger(current.size)||
      current.size<=0||jobs.has(current.job_id)||docs.has(current.document_id))return false;
    jobs.add(current.job_id);
    docs.add(current.document_id);
    return !known||(known.job_id===current.job_id&&known.document_id===current.document_id&&known.size===current.size);
  });
}

export async function matchFiles(draft:UploadDraft,receipts:Receipts,files:File[],signal:AbortSignal,
  previous:ReadonlyMap<string,File>=new Map()){
  if(files.length>draft.items.length||!validReceipts(draft,receipts,null))return null;
  // Only keep verified, still-pending keys. Do not mutate prior selections on a mismatch.
  const matches=new Map<string,File>();
  const missing=new Map<string,string[]>();
  const counts=new Map<string,number>();
  for(const [i,row] of draft.items.entries()){
    counts.set(row.stamp,(counts.get(row.stamp)??0)+1);
    if(receipts.items[i])continue;
    const earlier=previous.get(row.key);
    if(earlier)matches.set(row.key,earlier);
    else{
      const keys=missing.get(row.stamp)??[];
      keys.push(row.key);
      missing.set(row.stamp,keys);
    }
  }
  for(const file of files){
    const stamp=await fileStamp(file,draft.batch,signal);
    const available=counts.get(stamp)??0;
    if(!available)return null;
    counts.set(stamp,available-1);
    const key=missing.get(stamp)?.shift();
    if(key)matches.set(key,file);
  }
  return matches;
}
