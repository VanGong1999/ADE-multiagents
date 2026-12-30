import {expect,it} from "vitest";
import type {Atom,Page,Reading} from "../api/types";
import {canLocate,lineReadings} from "./readingRows";

function sample(a:string,b:string){
  const candidates=[a,b].map((text,i)=>({candidate_id:"id"+i,engine_id:"e"+i,page_index:0,
    text,granularity:"line",polygon:[[1,2],[3,4],[5,2]],localization:"native"} as Reading));
  const atom={atom_id:"line",kind:"line",page_index:0,reading_order:0,candidate_ids:["id0","id1","id1","hidden"]} as Atom;
  return {pages:[{page_index:0,render_artifact_id:"img",atoms:[atom]} as Page],candidates};
}
it("checks numbers without losing precision, punctuation or leading zeroes",()=>{
  for(const [a,b] of [["-12","12"],["12.40","1240"],["甲 003","甲 03"],["01/02","02/01"],["3",""]]){
    expect(lineReadings(sample(a!,b!))[0]?.kind).toBe(b ? "numbers" : "single");
  }
  expect(lineReadings(sample(" 总价 7","金额 7"))[0]?.kind).toBe("different");
  expect(lineReadings(sample(" é","e\u0301"))[0]?.kind).toBe("equal");
});
it("keeps original segments separate, and never invents absent or cross-page readings",()=>{
  const doc=sample("1","2");
  const c=doc.candidates[1]!;
  c.engine_id="e0";
  expect(lineReadings(doc)[0]?.kind).toBe("segments");
  c.page_index=2;
  const row=lineReadings(doc)[0]!;
  expect(row.kind).toBe("single");
  expect(row.readings).toHaveLength(1);
  expect(canLocate(row,c)).toBe(false);
  c.page_index=0;c.granularity="word";
  expect(lineReadings(doc)[0]?.kind).toBe("single");
  expect(lineReadings({pages:doc.pages})).toEqual([]);
});
it("requires a visible image and the actual candidate polygon",()=>{
  const doc=sample("A","B");
  const row=lineReadings(doc)[0]!, c=row.readings[0]!;
  expect(canLocate(row,c)).toBe(true);
  expect(canLocate({...row,source:false},c)).toBe(false);
  expect(canLocate(row,{...c,polygon:null})).toBe(false);
  expect(canLocate(row,{...c,localization:"unavailable"})).toBe(false);
});
it("does not score a row spanning two cells as two numeric disagreements",()=>{
  const doc=sample("25","25 14");
  const page=doc.pages[0]!;
  page.atoms.push({...page.atoms[0]!,atom_id:"second",candidate_ids:["id1"]});
  const rows=lineReadings(doc);
  expect(rows.map(r=>r.kind)).toEqual(["segments","segments"]);
  expect([...rows[0]!.spanning]).toEqual(["id1"]);
});
it("keeps a third engine's spanning line out of the digit comparison without hiding a real discrepancy",()=>{
  const doc=sample("25","26");
  const page=doc.pages[0]!, first=page.atoms[0]!;
  doc.candidates.push({...doc.candidates[0]!,candidate_id:"wide",engine_id:"e2",text:"25 14"});
  first.candidate_ids!.push("wide");
  page.atoms.push({...first,atom_id:"next",candidate_ids:["wide"]});
  const [row]=lineReadings(doc);
  expect(row?.kind).toBe("numbers");
  expect(row?.comparable.map(c=>c.text)).toEqual(["25","26"]);
  expect(row?.search).toContain("25 14");
});

it.each([
  ["100元","100万元"],["－ ￥ 100","￥ 100"],[".5","5"],["12 %","12 ‰"],
  ["100元/月","100元/年"],["USD 100","EUR 100"],["100 美 元","100元"],
])("prioritizes numeric context changes in %s and %s",(left,right)=>{
  expect(lineReadings(sample(left,right))[0]?.kind).toBe("numbers");
});

it("keeps currency width as a text change and currency substitution as a numeric change",()=>{
  expect(lineReadings(sample("￥100","¥100"))[0]?.kind).toBe("different");
  expect(lineReadings(sample("￥100","$100"))[0]?.kind).toBe("numbers");
});
