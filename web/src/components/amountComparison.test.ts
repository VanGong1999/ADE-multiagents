import {expect,it} from "vitest";
import type {Atom,Evidence,Field} from "../api/types";
import {amountComparison} from "./SourceLines";

const identity={document_id:"x",revision:4};
const line={kind:"line",atom_id:"a",page_index:1,text:"𠀀 10元（拾元整）",text_span:[0,10]} as Atom;
const atoms=new Map([["a",line]]);
const citation={...identity,page_index:1,atom_id:"a",text_span:[6,9]} as Evidence;
const field={unit:"CNY",reasons:[],raw:"10元",evidence:[{...citation,text_span:[2,5]}],
  cny_check:{version:1,citation,status:"unreadable",computed:null,raw:"拾元整"}} as unknown as Field;
it("validates each side against the full source including non-BMP prefixes",()=>{
  const pair=amountComparison(field,atoms,identity);
  expect(pair?.words.left).toBe("𠀀 10元（");
  expect(pair?.digits.right).toBe("（拾元整）");
});
it.each([{page_index:0},{revision:3},{atom_id:"old"},{text_span:[5,8]},{document_id:"y"}])("hides a stale amount comparison %o",change=>{
  const check={...field.cny_check!,citation:{...citation,...change} as Evidence};
  expect(amountComparison({...field,cny_check:check},atoms,identity)).toBeNull();
});
it("does not reuse machine readings for a correction or ACL-redacted field",()=>{
  expect(amountComparison({...field,reasons:["REDACTED_BY_ACL"]},atoms,identity)).toBeNull();
  expect(amountComparison({...field,review:{decision:"correct"} as Field["review"]},atoms,identity)).toBeNull();
});

it("requires an exact prior header on the same page for a stacked comparison",()=>{
  const title="合同总价";
  const offset=(ev:Evidence)=>({...ev,text_span:ev.text_span!.map(x=>x+4) as [number,number]});
  const pages=new Map(atoms);
  pages.set("a",{...line,text_span:[4,14]});
  pages.set("head",{...line,atom_id:"head",text:title,text_span:[0,4]});
  const check={...field.cny_check!,citation:offset(citation)};
  const ref={...citation,atom_id:"head",text_span:[0,4]} as Evidence;
  const stacked={...field,evidence:[offset(field.evidence[0]!)],cny_check:{...check,header:{raw:title,citation:ref}}};
  expect(amountComparison(stacked,pages,identity)?.header?.raw).toBe(title);
  for(const change of [{revision:3},{page_index:2},{text_span:[0,3]},{document_id:"other"}]){
    const header={raw:title,citation:{...ref,...change} as Evidence};
    expect(amountComparison({...stacked,cny_check:{...check,header}},pages,identity)).toBeNull();
  }
});
