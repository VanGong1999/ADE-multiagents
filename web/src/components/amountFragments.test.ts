import {expect,it} from "vitest";
import {evidenceRanges,valueRanges} from "./valueRanges";

it.each(["12,O00.00元","￥2I0.00","￥4Ｏ9.00元","10.00O","L123元","８5.20元"])(
  "does not present a damaged numeral as a smaller standalone amount %s",text=>{
    expect(valueRanges(text,"amount")).toEqual([]);
  });
it.each(["CNY 1,130.00元","人民币13.00元","￥9,992.00","RMB30.00","30.00元"])(
  "retains the complete valid amount %s",value=>{
    const text="金额："+value+"（含税）";
    expect(valueRanges(text,"amount").map(r=>text.slice(r.start,r.end))).toEqual([value]);
  });
it("respects both row boundaries and distinguishes the next tax amount",()=>{
  const head="原条款（￥22，3   ",tail="   10.00）（含税），税额 10.00元";
  const a=evidenceRanges(head,"amount","",{part:"head",literal:"￥22，3"});
  expect(a.map(v=>[v.kind,head.slice(v.start,v.end)])).toEqual([["fragment","￥22，3"]]);
  const b=evidenceRanges(tail,"amount","",{part:"tail",literal:"10.00"});
  expect(b.map(v=>[v.kind,tail.slice(v.start,v.end)])).toEqual([
    ["fragment","10.00"],["qualifier","含税"],["qualifier","税额"],["figure","10.00元"]
  ]);
});
it("ignores stale or interior fragment coordinates",()=>{
  expect(evidenceRanges("新行 90", "amount","",{part:"tail",literal:"90"})).toEqual([]);
  expect(evidenceRanges("￥12，3", "amount","",{part:"head",literal:"￥12，4"})).toEqual([]);
});
