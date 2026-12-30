import {expect,it} from "vitest";
import type {Atom,Evidence,Field} from "../api/types";
import {sourceLocations} from "./SourceLines";

const identity={document_id:"sample",revision:2};
const text="合同编号：AZ-41；乙方合同编码：AZ-41";
const end=Array.from(text).length;
const atoms=new Map([["line",{atom_id:"line",kind:"line",text,page_index:1,text_span:[0,end]} as Atom]]);
const hit={...identity,atom_id:"line",page_index:1,text_span:[5,10]} as Evidence;
const second:Evidence={...hit,text_span:[end-5,end]};
function makeField(name:string,citation=second):Field {
  return {name,path:name,schema_path:name,normalized:"AZ-41",type:"string",critical:true,
    unit:null,role:null,p_correct:null,disposition:"needs_review",provenance:null,sources:["rules"],raw:"AZ-41",reasons:[],evidence:[hit],
    alternatives:[{atom_id:"line",value:"AZ-41",raw:"AZ-41",party_only:true,citation}]};
}

it("keeps the scope of each occurrence of an identical reading",()=>{
  const rows=sourceLocations(makeField("records[3].contract_no"),atoms,identity);
  expect(rows.map(row=>row.badge)).toEqual(["primaryReading","partyNumber"]);
  expect(rows[0]?.id).not.toBe(rows[1]?.id);
});
it.each(["sign_date","contract_no"])("marks the party-only primary for %s",name=>{
  const field=makeField(name);
  field.reasons=[name==="contract_no"?"CONTRACT_NUMBER_PARTY_ONLY":"DATE_SIGNATORY_ONLY"];
  field.alternatives=[];
  expect(sourceLocations(field,atoms,identity)[0]?.badge).toBe(name==="contract_no"?"partyNumber":"partyDate");
});
it.each([{page_index:0},{revision:1},{atom_id:"wrong"},{document_id:"other"},{text_span:[3,8]}])(
  "never attaches a party badge to a stale alternative %o",patch=>{
    const field=makeField("contract_no",{...second,...patch} as Evidence);
    expect(sourceLocations(field,atoms,identity).some(row=>row.badge==="partyNumber")).toBe(false);
  });
it("does not label unrelated fields",()=>{
  expect(sourceLocations(makeField("invoice_no"),atoms,identity).map(r=>r.badge)).toEqual([null,null]);
});
