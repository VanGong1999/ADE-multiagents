import {expect,it} from "vitest";
import type {Page,Reading} from "../api/types";
import {pageNumbers} from "./numberDifferences";

const pages:Page[]=[0,1,2].map(page_index=>({page_index,width_px:600,height_px:800,render_artifact_id:page_index===2?null:"img",atoms:[],outcome:"ok",failure_reason:null,printed_label:null}));
const row=(candidate_id:string,text:string,engine_id="E09",page_index=0)=>({
  page_index,candidate_id,engine_id,text,granularity:"line",polygon:null,localization:"unavailable"
} as Reading);

it("preserves counts, original punctuation, signs, percentages and literal offsets",()=>{
  const a=row("a","📑 合同 002 +30.00 12% 12%"),b=row("b","002 30.00 12%", "E02");
  const result=pageNumbers({pages,candidates:[a,a,b]},"");
  expect(result.pages).toBe(1);
  expect(result.differences.map(x=>x.value)).toEqual(["+30.00","12%","30.00"]);
  expect(result.differences[1]?.sources.map(x=>x.hit?.positions.length)).toEqual([2,1]);
  const first=result.differences[0]!.sources[0]!.hit!.positions[0]!;
  expect(first.line.text.slice(first.offset,first.offset+6)).toBe("+30.00");
});
it("compares only visible pages with multiple engines and never counts child words",()=>{
  const candidates=[row("a","10"),row("b","20","E02",1),row("c","hidden 01","E02",2),
    row("d","hidden 02","E09",2),{...row("e","30","E02"),granularity:"word"}];
  expect(pageNumbers({pages,candidates},"")).toEqual({pages:0,differences:[]});
  candidates.push(row("f","empty","E02"));
  expect(pageNumbers({pages,candidates},"0").differences.map(x=>x.value)).toEqual(["10"]);
  expect(pageNumbers({pages,candidates},"1").pages).toBe(0);
});
it("does not treat order or changed wrapping as numeric disagreements",()=>{
  const candidates=[row("a","日期 2025/01/01 含税 3,000.00"),row("b","金额 3,000.00","E02"),row("c","2025/01/01","E02")];
  expect(pageNumbers({pages,candidates},"")).toEqual({pages:1,differences:[]});
});

it("keeps every differing occurrence on its own page with exact line and offset",()=>{
  const a=row("a","📑 20 20"),b=row("b","合计 20"),other=row("c","总额 20","E02");
  const result=pageNumbers({pages,candidates:[a,a,b,other,row("d","20","E02",1)]},"");
  const sources=result.differences[0]!.sources;
  expect(sources[0]!.hit?.positions.map(p=>[p.line.candidate_id,p.offset])).toEqual([["a",3],["a",6],["b",3]]);
  expect(sources[1]!.hit?.positions.map(p=>p.line.candidate_id)).toEqual(["c"]);
});

it("keeps financial cues attached to the exact printed digits and offsets",()=>{
  const a=row("a","📑 － ￥ 100 万 元／月  .5 ‰"),b=row("b","📑 ￥ 100 元／年  5 %","E02");
  const {differences}=pageNumbers({pages,candidates:[a,b]},"");
  expect(differences.map(d=>d.value)).toEqual(["－ ￥ 100 万 元／月",".5 ‰","￥ 100 元／年","5 %"]);
  for(const {value,sources} of differences)for(const {hit} of sources)for(const {line,offset} of hit?.positions??[]){
    expect(line.text.slice(offset,offset+value.length)).toBe(value);
  }
});

it("does not attach money across lines, inside longer words or to kilogram quantities",()=>{
  const candidates=[row("a","ABCUSD 100 千克  20\n万元  30\n%"),row("b","100 20 30","E02")];
  expect(pageNumbers({pages,candidates},"").differences).toEqual([]);
});

it("groups currency width variants but preserves each source spelling on unequal counts",()=>{
  const a=row("a","￥100 ＄99"),b=row("b","¥100 $99","E02");
  expect(pageNumbers({pages,candidates:[a,b]},"").differences).toEqual([]);
  const result=pageNumbers({pages,candidates:[a,b,row("c","¥100")]},"");
  expect(result.differences).toHaveLength(1);
  expect(result.differences[0]?.sources.map(s=>s.hit?.positions.map(p=>p.value)))
    .toEqual([["￥100","¥100"],["¥100"]]);
});

it("never counts one currency symbol for both adjacent prices",()=>{
  const a=row("a","￥100 $99  22USD 33USD"),b=row("b","no values","E02");
  expect(pageNumbers({pages,candidates:[a,b]},"").differences.map(d=>d.value))
    .toEqual(["￥100","$99","22USD","33USD"]);
});
