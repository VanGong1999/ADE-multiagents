import {it,expect} from "vitest";
import type {Atom,Field,Reading,Page} from "../api/types";
import {criticalChecks} from "./CriticalChecks";
import {citedReadings} from "./FieldReadings";
import {lineReadings} from "./readingRows";

const identity={document_id:"file-A",revision:4};
function examples(){
  const atoms=new Map<string,Atom>();
  const pages:Page[]=[],candidates:Reading[]=[];
  const evidence=[];
  for(let page_index=0;page_index<2;page_index++){
    const i=page_index,id="line"+i,base=i*20,raw="Q-21"+i;
    const line={kind:"line",page_index,atom_id:id,text:"合同编号："+raw,text_span:[base,base+10],candidate_ids:["t"+i,"p"+i]} as Atom;
    const word={kind:"word",page_index,atom_id:"word"+i,text:raw,text_span:[base+5,base+10],parent_id:id} as Atom;
    atoms.set(line.atom_id,line);
    atoms.set(word.atom_id,word);
    pages.push({page_index,atoms:[line,word]} as Page);
    for(const [engine_id,suffix] of [["E09","t"],["E10","p"]] as const){
      candidates.push({engine_id,page_index,candidate_id:suffix+i,text:"合同编号："+raw,granularity:"line"} as Reading);
    }
    evidence.push({...identity,atom_id:word.atom_id,page_index,text_span:word.text_span});
  }
  const field={critical:true,raw:"Q-210",evidence:[evidence[0]],reasons:["FIELD_CONFLICT"],
    alternatives:[{atom_id:"word1",raw:"Q-211",citation:evidence[1]}]} as unknown as Field;
  return {field,atoms,pages,candidates};
}

it.each(["complete","acl","revision","document","clipped","page","same_engine","no_link","rejected","missing_parent"])("maps only visible cited sources %s",change=>{
  const {field,atoms,pages,candidates}=examples();
  const view={...identity};
  if(change==="acl")field.reasons.push("REDACTED_BY_ACL");
  if(change==="revision")view.revision++;
  if(change==="document")view.document_id="file-B";
  if(change==="clipped")field.raw="Q-21";
  if(change==="page")candidates[0]!.page_index=1;
  if(change==="same_engine")candidates[0]!.engine_id="E10";
  if(change==="no_link")field.alternatives[0]!.atom_id="elsewhere";
  if(change==="missing_parent")atoms.delete("line0");
  if(change==="rejected")field.review={decision:"reject"} as Field["review"];
  const result=citedReadings(field,atoms,view,lineReadings({pages,candidates}));
  expect(result.map(row=>row.atom)).toEqual(change==="complete"?["line0","line1"]:
    change==="no_link"?["line0"]:["clipped","page","same_engine","missing_parent"].includes(change)?["line1"]:[]);
});
it("conversion stays actionable and cannot mask a contradiction",()=>{
  const {field}=examples();
  field.normalized="8999.00";
  field.reasons=["CNY_WORDS_ONLY"];
  expect(criticalChecks([field])[0]).toMatchObject({state:"spelling",actionable:true});
  field.reasons.push("FIELD_CONFLICT");
  expect(criticalChecks([field])[0]?.state).toBe("conflict");
});
