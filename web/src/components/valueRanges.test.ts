import { expect, it } from "vitest";
import { evidenceRanges, valueRanges } from "./valueRanges";

it("preserves literal offsets and thousands separators in the current line", () => {
  const text = "𠀀 ￥12,345.67元（含税） 6.00%";
  expect(valueRanges(text, "amount").map(x => text.slice(x.start, x.end))).toEqual(["￥12,345.67元"]);
  expect(valueRanges(text, "party_a")).toEqual([]);
});

it("does not highlight percentages, clause numbers and incomplete dates as prices", () => {
  for (const text of ["6.00 %", "2025.12.31", "3.02.6", "1,00.00", "200.01％", "13.000元", "5.03/年"]) {
    expect(valueRanges(text, "amount")).toEqual([]);
  }
  expect(valueRanges("年 月 日", "sign_date")).toEqual([]);
  expect(valueRanges("2024 年 2 月 3 日", "sign_date")).toHaveLength(1);
});

it("keeps the amount after a matched currency prefix and marks qualifiers separately", () => {
  const text = "人民币1,200.00元（壹 仟贰佰元整）含税，税率6.00%";
  const cues = evidenceRanges(text,"records[4].amount","人民币");
  expect(cues.map(c=>[c.kind,text.slice(c.start,c.end)])).toEqual([
    ["keyword","人民币"],["figure","1,200.00元"],["words","壹 仟贰佰元整"],
    ["qualifier","含税"],["qualifier","税率"],["qualifier","6.00%"],
  ]);
  expect(evidenceRanges(text, "records[0].line_items[0].amount", "")).toEqual([]);
});

it("keeps arbitrary search spans disjoint and ordered", () => {
  const text="预付12,345.00元不含税";
  for (let i=0;i<text.length;i++) for(let j=i+1;j<=text.length;j++) {
    const ranges=evidenceRanges(text,"total",text.slice(i,j));
    expect(ranges.every((r,k)=>r.start<r.end && r.start>=(ranges[k-1]?.end??0))).toBe(true);
    expect(ranges.map(r=>text.slice(r.start,r.end)).join("")).toBe(text);
  }
});

it("marks the printed calendar including its original spacing and width",()=>{
  for(const day of ["二 〇 二 四 年 二 月 二 十 九 日","２０２４年二月二十九日","２ ０ ２ ４ 年 2 月 29 日","2024-02-29"]) {
    const text="签署日期："+day+"。";
    expect(evidenceRanges(text,"records[1].sign_date","").map(r=>text.slice(r.start,r.end))).toEqual([day]);
  }
  expect(valueRanges("2024-02/29","sign_date")).toEqual([]);
});
