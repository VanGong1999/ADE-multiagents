import type {Me} from "../api/types";

// These are lookup hints only. Every resumed row is checked against the API.
export interface RereadRef {
  job:string;
  document:string;
  revision:number;
  engine:string;
  key:string;
}
export const rereadLimit=20;
const lifetime=24*60*60*1000;
const batchPattern=/^batch_[a-f0-9]{32}$/;
const id=/^[a-zA-Z0-9_-]{1,40}$/;

export function prefix(me:Me){
  return "ocr.queue.v1:"+JSON.stringify([me.tenant_id,me.workspace_id,me.principal_id])+":";
}

export function decodeCheckpoint(raw:string|null,now=Date.now()):RereadRef[]|null {
  if(!raw||raw.length>8192)return null;
  try{
    const {created,items}=JSON.parse(raw);
    if(!Number.isSafeInteger(created)||created>now||now-created>=lifetime||
       !Array.isArray(items)||!items.length||items.length>rereadLimit)return null;
    const result:RereadRef[]=[];
    for(const {job,document,revision,key,engine} of items){
      if(typeof job!=="string"||!id.test(job)||typeof document!=="string"||!id.test(document)||
         typeof key!=="string"||!/^multi-ocr-[a-f0-9]{24}$/.test(key)||
         !Number.isSafeInteger(revision)||revision<1||!/^(E01|E04|E09|X_[a-z][a-z0-9_]{0,15}_[a-f0-9]{12})$/.test(engine)||
         result.some(r=>r.job===job||r.document===document||r.key===key))return null;
      result.push({job,document,revision,key,engine});
    }
    return result;
  }catch{return null;}
}

export function checkpoint(me:Me,batch:string,items?:RereadRef[]):boolean {
  if(!batchPattern.test(batch))return false;
  try{
    const name=prefix(me)+batch;
    if(!items?.length){sessionStorage.removeItem(name);return true;}
    const raw=JSON.stringify({created:Date.now(),items});
    if(!decodeCheckpoint(raw))return false;
    sessionStorage.setItem(name,raw);
    return true;
  }catch{return false;}
}

export function readCheckpoint(me:Me,batch:string){
  if(!batchPattern.test(batch))return null;
  try{
    const name=prefix(me)+batch;
    const rows=decodeCheckpoint(sessionStorage.getItem(name));
    if(!rows)sessionStorage.removeItem(name);
    return rows;
  }catch{return null;}
}

export function savedBatches(me:Me){
  const ids:string[]=[];
  try{
    const start=prefix(me);
    for(let i=sessionStorage.length-1;i>=0;i--){
      const key=sessionStorage.key(i);
      if(key?.startsWith(start)){
        const batch=key.slice(start.length);
        if(readCheckpoint(me,batch))ids.push(batch);
      }
    }
  }catch{/* Tab storage may be disabled. */}
  return ids;
}
