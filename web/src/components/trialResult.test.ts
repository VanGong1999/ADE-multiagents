import {expect,it} from "vitest";
import type {Page,Reading} from "../api/types";
import {trialResult} from "./trialResult";

const expected=["合成样张","ADE-456789","1286.50"];
const readings:Reading[]=expected.map((text,i)=>({
  page_index:0,engine_id:"custom",candidate_id:String(i),granularity:"line",text,
  localization:"unavailable",polygon:null,
}));
const result={job_id:"one",partial:false,status:"succeeded",document:{
  pages:[{} as Page],candidates:readings,
}};
const check=(rows:Reading[])=>trialResult({...result,document:{...result.document,candidates:rows}},"one","custom",expected);

it("preserves raw text and ignores whitespace only",()=>{
  const text="合成 样张\nADE-456789 1286.50";
  expect(check([{...readings[0]!,text}])).toEqual({text,exact:true});
  for(const wrong of ["1286.500","1,286.50","128650","1286.5","1286.５０"])
    expect(check([...readings.slice(0,2),{...readings[2]!,text:wrong}])?.exact).toBe(false);
  expect(check([...readings,...readings])?.exact).toBe(false);
  expect(check([...readings].reverse())?.exact).toBe(false);
});

it("does not score missing, partial, mixed or unrelated evidence",()=>{
  expect(check([])).toBeNull();
  for(const patch of [{page_index:1},{engine_id:"other"},{granularity:"block"},{text:"  "}]){
    expect(check([...readings,{...readings[0]!,...patch}])).toBeNull();
  }
  for(const patch of [{job_id:"two"},{partial:true},{status:"failed"},{document:{pages:[],candidates:readings}}]){
    expect(trialResult({...result,...patch},"one","custom",expected)).toBeNull();
  }
});
