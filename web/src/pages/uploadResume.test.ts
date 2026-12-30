import {afterEach,describe,expect,it,vi} from "vitest";
import {fileStamp,matchFiles,validReceipts,parseDraft,readDraft,saveDraft,type UploadDraft} from "./uploadResume";
import type {Me} from "../api/types";

const batch="upload-group-"+"a".repeat(24);
const original=new File(["%PDF-data"],"document.pdf");
const signal=new AbortController().signal;
function draft(stamp="c".repeat(64)):UploadDraft {
  return {created:Date.now(),batch,settings:{mode:"audit",engine:"duo",duo:["E04","X_glm_123456789abc"],
    schema:"purchase_contract",languages:"auto",resolution:"auto",pairDpi:"200",serial:true,
    orientation:false,deskew:false,recovery:false},items:["1","2"].map(k=>({
      key:"web-upload-"+k.repeat(24),stamp,confirmed:false,schemaChoice:null,languageChoice:null,
    }))};
}
const received={job_id:"job",document_id:"doc",filename:"document.pdf",size:9};

describe("upload resume",()=>{
  afterEach(()=>vi.unstubAllGlobals());
  it("ignores malformed, expired, duplicated and oversized records",()=>{
    const d=draft();
    expect(parseDraft(JSON.stringify(d))).toEqual(d);
    for(const value of [null,{}, {...d,created:Date.now()+50000},{...d,created:Date.now()-86400000},
      {...d,items:[d.items[0],d.items[0]]},{...d,items:[{...d.items[0],stamp:"file"}]},
      {...d,settings:{...d.settings,duo:["E04","E04"]}},{...d,settings:{...d.settings,engine:"not-an-engine"}},
      {...d,extra:"a".repeat(32769)}])expect(parseDraft(JSON.stringify(value))).toBeNull();
  });
  it("keeps tab hints separate by account, tenant and workspace",()=>{
    const me={principal_id:"p",tenant_id:"t",workspace_id:"w"} as Me;
    const store=new Map();
    vi.stubGlobal("sessionStorage",{getItem:store.get.bind(store),setItem:store.set.bind(store),removeItem:store.delete.bind(store)});
    const d=draft();
    expect(saveDraft(me,d)).toBe(true);
    for(const field of ["principal_id","tenant_id","workspace_id"])expect(readDraft({...me,[field]:"x"})).toBeNull();
    expect(readDraft(me)).toEqual(d);
    expect(saveDraft(me,null)).toBe(true);
    expect(readDraft(me)).toBeNull();
    vi.stubGlobal("sessionStorage",undefined);
    expect(saveDraft(me,d)).toBe(false);
  });
  it("matches identical copies one for one, accepts only the missing files and stops on deletion",async()=>{
    const stamp=await fileStamp(original,batch,signal);
    const d=draft(stamp);
    const result={batch_id:"batch",items:[received,null]};
    const key=d.items[1]!.key;
    expect((await matchFiles(d,result,[original],signal))?.get(key)).toBe(original);
    expect((await matchFiles(d,result,[original,original],signal))?.size).toBe(1);
    expect((await matchFiles(d,{...result,items:[null,null]},[original],signal))?.size).toBe(1);
    expect(await matchFiles(d,result,[new File(["%PDF-datA"],"document.pdf")],signal)).toBeNull();
    expect(await matchFiles(d,result,[new File([original],"new.pdf")],signal)).toBeNull();
    expect(await fileStamp(original,batch+"changed",signal)).not.toBe(stamp);
    d.items[1]!.confirmed=true;
    expect(await matchFiles(d,result,[original],signal)).toBeNull();
  });
  it("includes the last chunk and aborts without accessing storage",async()=>{
    const part=new Uint8Array(1024*1024);
    const first=new File([part,"a"],"test");
    const last=new File([part,"b"],"test");
    expect(await fileStamp(first,batch,signal)).not.toBe(await fileStamp(last,batch,signal));
    await expect(fileStamp(first,batch,AbortSignal.abort())).rejects.toThrow();
  });
});

it("checks the keyword pair and template during recovery",()=>{
  const data=draft();
  data.settings.schema="body";
  const rule={first:"Purchase Contract",second:"合同编号",target:"registry:sch_123"};
  data.settings.bodyRules=[rule];
  expect(parseDraft(JSON.stringify(data))).toEqual(data);
  for(const invalid of [[],[rule,rule],[{...rule,first:"合同"}],[{...rule,target:""}]]){
    data.settings.bodyRules=invalid;
    expect(parseDraft(JSON.stringify(data))).toBeNull();
  }
});

it("restores only a boolean reread preference, including older drafts",()=>{
  const d=draft();
  expect(parseDraft(JSON.stringify(d))?.settings.skipRepair).toBeUndefined();
  d.settings.skipRepair=true;
  expect(parseDraft(JSON.stringify(d))?.settings.skipRepair).toBe(true);
  expect(parseDraft(JSON.stringify({...d,settings:{...d.settings,skipRepair:"false"}}))).toBeNull();
});

it("matches across separate selections, keeps earlier originals and rejects unrelated extras atomically",async()=>{
  const second=new File(["%PDF-alt!"],original.name);
  const d=draft(await fileStamp(original,batch,signal));
  d.items[1]!.stamp=await fileStamp(second,batch,signal);
  const receipts={batch_id:"batch",items:[null,null]};
  const first=await matchFiles(d,receipts,[second],signal);
  expect(first?.size).toBe(1);
  expect(first?.get(d.items[1]!.key)).toBe(second);
  expect(await matchFiles(d,receipts,[original,new File(["x"],"unrelated.pdf")],signal,first!)).toBeNull();
  expect(first?.size).toBe(1);
  for(const files of [[original],[original,second]]){
    const done=await matchFiles(d,receipts,files,signal,first!);
    expect(done?.get(d.items[0]!.key)).toBe(original);
    expect(done?.get(d.items[1]!.key)).toBe(second);
  }
});

it("reconciles late server receipts and never keeps an already received copy",async()=>{
  const d=draft(await fileStamp(original,batch,signal));
  const receipts={batch_id:"batch",items:[null,null]};
  const first=await matchFiles(d,receipts,[original],signal);
  expect(first?.size).toBe(1);
  const updated=await matchFiles(d,{...receipts,items:[received,null]},[original],signal,first!);
  expect([...updated!.keys()]).toEqual([d.items[1]!.key]);
});

it("refuses missing, reassigned, duplicate and malformed receipts before resuming",()=>{
  const d=draft();
  const known={batch_id:"batch",items:[received,null]};
  expect(validReceipts(d,known,null)).toBe(true);
  for(const next of [
    {...known,batch_id:"other"},{...known,items:[null,null]},{...known,items:[received,received]},
    {...known,items:[{...received,job_id:"changed"},null]},
    {...known,items:[{...received,document_id:"changed"},null]},
    {...known,items:[received,{...received,job_id:"new",document_id:"new",size:-1}]},
  ])expect(validReceipts(d,next,known)).toBe(false);
});

it("restores CPU and scoped reader preferences without coercing page parallelism",()=>{
  const d=draft();
  d.settings.duo=null;
  d.settings.engine="mobile-glm";
  d.settings.parallelPages=true;
  d.items[0]!.engineChoice="E10";
  expect(parseDraft(JSON.stringify(d))).toEqual(d);
  expect(parseDraft(JSON.stringify({...d,settings:{...d.settings,parallelPages:"yes"}}))).toBeNull();
});
