import {expect,it} from "vitest";
import {signingRelation,signingExcerpt} from "./reviewCandidates";

it.each([
  ["2028-02-29","2028-02-29","sameDay"],
  ["2028-02-29","2028-02","partial"],
  ["2028-02","2028-02-18","partial"],
  ["2027-01","2027-01","monthPair"],
  ["2027-01","2028-01","different"],
  ["2027-01-21","2027-01-22","different"],
  ["2027-03-21","2027-01","different"],
  ["2027-02-29","2027-02","unclear"],
  [null,"2028-02-29","unclear"],
  ["2028-02",null,"unclear"],
])("classifies %s and %s",(a,b,status)=>expect(signingRelation(a,b)).toBe(status));

it("locates the printed date on the second signature even with another identical string",()=>{
  const before="🔎 甲方签署日期：2028年12月8日 乙方签 约 日 期：";
  const lo=Array.from(before).length;
  const raw="2028年12月8日";
  expect(signingExcerpt({text:before+raw+"。",signing_spans:[[lo,lo+raw.length]]},raw)).toEqual({
    before,after:"。",raw,label:"乙方签 约 日 期"
  });
});

it("does not invent a highlight for invalid, ambiguous or absent spans",()=>{
  for(const spans of [undefined,[],[[1,4]],[[0,3],[3,6]],[[-1,3]],[[0,7]]] as ([number,number][]|undefined)[]){
    expect(signingExcerpt({text:"012012",signing_spans:spans},"012")).toBeNull();
  }
  expect(signingExcerpt(undefined,"0")).toBeNull();
});
