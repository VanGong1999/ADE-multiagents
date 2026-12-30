import {expect,it} from "vitest";
import type {Atom,Evidence,Field} from "../api/types";
import {amountComparison} from "./SourceLines";

const identity={document_id:"x",revision:4};
const atoms=new Map(["壹拾","元整（￥10）"].map((text,i)=>[String(i),{
  kind:"line",atom_id:String(i),page_index:1,text,text_span:i?[3,10]:[0,2],
} as Atom]));
const ref=(atom_id:string,start:number,end:number)=>({...identity,page_index:1,atom_id,text_span:[start,end]} as Evidence);
const field={unit:"CNY",reasons:[],raw:"￥10",evidence:[ref("1",6,9)],
  cny_check:{version:2,citation:ref("0",0,2),status:"match",computed:"10.00",raw:"壹拾",
    continuation:{raw:"元整",citation:ref("1",3,5)}}} as unknown as Field;
it("shows a contiguous capital continuation before figures in the same source line",()=>{
  const pair=amountComparison(field,atoms,identity);
  expect(pair?.tail?.right).toBe("（￥10）");
  expect(pair?.digits.left).toBe("元整（");
});
it.each([{revision:3},{page_index:2},{text_span:[4,6]},{document_id:"elsewhere"}])("rejects stale continuation %o",change=>{
  const check=field.cny_check!, part=check.continuation!;
  const continuation={...part,citation:{...part.citation,...change} as Evidence};
  expect(amountComparison({...field,cny_check:{...check,continuation}},atoms,identity)).toBeNull();
});
it("requires ordered spans and the two-part receipt format",()=>{
  const check=field.cny_check!;
  expect(amountComparison({...field,cny_check:{...check,version:1}},atoms,identity)).toBeNull();
  expect(amountComparison({...field,cny_check:{...check,raw:"元整",citation:ref("1",3,5),
    continuation:{raw:"壹拾",citation:ref("0",0,2)}}},atoms,identity)).toBeNull();
});

const labels=new Map(atoms);
labels.set("2",{kind:"line",atom_id:"2",page_index:1,text:"（含税）",text_span:[11,15]} as Atom);
const marker={raw:"（含税）",citation:ref("2",11,15)};
const separate={...field,reasons:["CNY_TAX_MARKER_SEPARATE"],cny_check:{...field.cny_check!,tax_marker:marker}};
it("binds a separate tax label only to its corresponding review reason",()=>{
  expect(amountComparison(separate,labels,identity)?.marker?.raw).toBe("（含税）");
  expect(amountComparison({...separate,reasons:[]},labels,identity)).toBeNull();
  expect(amountComparison({...separate,cny_check:field.cny_check},labels,identity)).toBeNull();
});
it.each([{revision:3},{page_index:0},{atom_id:"1"},{text_span:[12,15]}])("rejects displaced tax evidence %o",change=>{
  const tax_marker={...marker,citation:{...marker.citation,...change} as Evidence};
  expect(amountComparison({...separate,cny_check:{...separate.cny_check,tax_marker}},labels,identity)).toBeNull();
});
