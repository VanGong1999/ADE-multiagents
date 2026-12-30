import {expect,it} from "vitest";
import type {Atom,Evidence,Field} from "../api/types";
import {sourceLocations} from "./SourceLines";

const identity={document_id:"local", revision:5};
const ev={...identity,page_index:0,atom_id:"a",text_span:[2,4]} as Evidence;
const line={kind:"line",text:"𠀀 20 21",text_span:[0,7],page_index:0,atom_id:"a"} as Atom;
const atoms=new Map([["a",line]]);
function input(citation:Evidence) {
  return {raw:"20", reasons:["FIELD_CONFLICT"], evidence:[ev],
    alternatives:[{raw:"21",atom_id:"a",citation}]} as Field;
}
it("uses the full span for two readings in a single physical line",()=>{
  const f=input({...ev,text_span:[5,7]});
  expect(sourceLocations(f,atoms,identity).map(r=>[r.id,r.raw])).toEqual([["0/2/4","20"],["0/5/7","21"]]);
});
it.each([{page_index:1},{revision:6},{document_id:"other"},{atom_id:"b"}])("ignores a mismatched citation %o",change=>{
  expect(sourceLocations(input({...ev,text_span:[5,7],...change}),atoms,identity)).toHaveLength(1);
});
it("drops redacted or superseded readings and deduplicates citations",()=>{
  const f=input(ev);
  f.alternatives[0]!.raw="20";
  expect(sourceLocations(f,atoms,identity)).toHaveLength(1);
  expect(sourceLocations(f,atoms,{...identity,revision:7})).toHaveLength(0);
  expect(sourceLocations({...f,reasons:["REDACTED_BY_ACL"]},atoms,identity)).toHaveLength(0);
});
