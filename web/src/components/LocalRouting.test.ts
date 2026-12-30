import {expect,it} from "vitest";
import type {Engine} from "../api/types";
import {localPair} from "./LocalRouting";
import {parseCheckpoint,restoreSettings} from "./uploadCheckpoint";

const cpu=(id:string):Engine=>({id,name:id,kind:"local_cli",status:"observed_local",dispatchable:true,
  provider_loaded:true,enabled_in_profile:true,default:id==="E09",scan_options:true});
const tesseract=cpu("E09"),mobile=cpu("E10");
it("only makes a checked local pair automatic",()=>{
  expect(localPair([mobile,tesseract])).toBe(true);
  expect(localPair([tesseract,mobile])).toBe(true);
  for(const list of [[tesseract],[mobile],[mobile,mobile],[mobile,tesseract,cpu("E02")],
    [tesseract,{...mobile,provider_loaded:false}],[tesseract,{...mobile,enabled_in_profile:false}],
    [tesseract,{...mobile,scan_options:false}],[tesseract,{...mobile,dispatchable:false}],
    [tesseract,{...mobile,input_scope:"pinned_pdf_pages" as const}]])expect(localPair(list)).toBe(false);
});
const parse=(settings:object)=>parseCheckpoint(JSON.stringify({batchKey:"upload-group-"+"b".repeat(24),
  expires:Date.now()+60000,slots:[{key:"web-upload-"+"c".repeat(24),fingerprint:"a".repeat(64),
    settings:{mode:"balanced",languages:"auto",...settings}}]}));
it.each([["E10"],["E09"],["FIXTURE"],undefined].map(engines=>({engines})))("restores parallel pages on a single reader $engines",({engines})=>{
  const saved=parse({engines,page_parallelism:2})!;
  expect(JSON.parse(restoreSettings(saved.slots[0]!,[])!)).toEqual({mode:"balanced",languages:"auto",engines,page_parallelism:2});
});
it.each([{engines:["E01"]},{engines:["E09","E10"]},{page_parallelism:3},{page_parallelism:true}])(
  "rejects invalid concurrency on resume %s",v=>expect(parse({page_parallelism:2,...v})).toBeNull());
