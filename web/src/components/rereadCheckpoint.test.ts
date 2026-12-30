import {afterEach, expect, it, vi} from "vitest";
import type {Me} from "../api/types";
import {checkpoint, decodeCheckpoint, readCheckpoint, savedBatches} from "./rereadCheckpoint";

const item={job:"job_a",document:"doc_a",engine:"E01",revision:1,key:"multi-ocr-"+"a".repeat(24)};
const me={tenant_id:"t",workspace_id:"w",principal_id:"p"} as Me;
const batch="batch_"+"b".repeat(32);
afterEach(()=>vi.unstubAllGlobals());

it("rejects expired, duplicate, malformed and oversized queues",()=>{
  for(const items of [[item,item],[null],[],[{...item,key:"bad"}],[{...item,revision:0}],
    [{...item,engine:"external"}],[{...item,job:"../other"}],Array(21).fill(item)]){
    expect(decodeCheckpoint(JSON.stringify({created:0,items}),1)).toBeNull();
  }
  const raw=JSON.stringify({created:1,items:[item]});
  expect(decodeCheckpoint(raw,0)).toBeNull();
  expect(decodeCheckpoint(raw,86400001)).toBeNull();
  expect(decodeCheckpoint(raw,86400000)).toEqual([item]);
});

it("isolates recovery by tenant, workspace and user and tolerates disabled storage",()=>{
  const data=new Map<string,string>();
  vi.stubGlobal("sessionStorage",{
    get length(){return data.size;},key:(i:number)=>[...data.keys()][i],
    getItem:(k:string)=>data.get(k),setItem:(k:string,v:string)=>data.set(k,v),removeItem:(k:string)=>data.delete(k),
  });
  expect(checkpoint(me,batch,[item])).toBe(true);
  for(const field of ["tenant_id","workspace_id","principal_id"]){
    expect(savedBatches({...me,[field]:"other"})).toEqual([]);
  }
  expect(savedBatches(me)).toEqual([batch]);
  expect(readCheckpoint(me,batch)).toEqual([item]);
  expect(checkpoint(me,batch)).toBe(true);
  expect(data.size).toBe(0);
  vi.stubGlobal("sessionStorage",undefined);
  expect(checkpoint(me,batch,[item])).toBe(false);
  expect(savedBatches(me)).toEqual([]);
});
