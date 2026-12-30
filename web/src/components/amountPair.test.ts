import {it,expect} from "vitest";
import type {AmountPair,Atom,Evidence,EvidenceReceipt,Field} from "../api/types";
import {verifiedSelection} from "./AmountPair";
import {reviewedPair} from "./SourceLines";

const pair:AmountPair={head:"￥11,0",tail:"03.00",value:"11003.00",words:"壹万壹仟零叁元整",atoms:["a","b"],engines:["E10"]};
function receipt(){
  const basic={page_index:0,kind:"line",polygon:[[0,1],[1,1],[1,2],[0,2]]};
  return {revision:2,amount_pair:{...pair},coverage:{complete:true},hits:[
    {...basic,atom_id:"a",text:pair.words+"（"+pair.head,
      split_check:{head:pair.head,tail:pair.tail,words:pair.words,status:"match",computed:pair.value,selectable:true,next_atom:"b"}},
    {...basic,atom_id:"b",text:pair.tail+"）（含税）"}
  ]} as unknown as EvidenceReceipt;
}
it.each(["ok","revision","reversed","hidden","different","partial","blocked","without_geometry","wrong_page"])("requires two current observations before drafting %s",test=>{
  const item=receipt();
  if(test==="revision")item.revision++;
  if(test==="reversed")item.hits.reverse();
  if(test==="hidden")item.hits.pop();
  if(test==="different")item.hits[1]!.text="09.00";
  if(test==="partial")item.coverage!.complete=false;
  if(test==="blocked")item.hits[0]!.split_check!.selectable=false;
  if(test==="without_geometry")item.hits[0]!.polygon=null;
  if(test==="wrong_page")item.hits[1]!.page_index=2;
  expect(verifiedSelection(item,["a","b"],2)).toEqual(test==="ok"?pair:null);
});

it.each(["verified","wrong_value","different_doc","reversed","redacted","stale_words","other_decision"])("revalidates all spans when reopening %s",test=>{
  const id={document_id:"doc",revision:2};
  const atoms=new Map(receipt().hits.map((hit,i)=>{
    const start=i?24:0;
    return [hit.atom_id,{...hit,text_span:[start,start+hit.text.length]} as unknown as Atom];
  }));
  const ev=(atom_id:string,start:number,len:number)=>({...id,page_index:0,atom_id,text_span:[start,start+len]} as Evidence);
  const field={unit:"CNY",reasons:[],normalized:pair.value,evidence:[ev("a",pair.words.length+1,pair.head.length),ev("b",24,pair.tail.length)],
    review:{decision:"correct",amount_pair:{...pair,words_citation:ev("a",0,pair.words.length)}}} as unknown as Field;
  if(test==="different_doc")field.evidence[1]!.document_id="other";
  if(test==="wrong_value")field.normalized="3.00";
  if(test==="reversed")field.evidence.reverse();
  if(test==="redacted")field.reasons.push("REDACTED_BY_ACL");
  if(test==="stale_words")field.review!.amount_pair!.words_citation.revision++;
  if(test==="other_decision")field.review!.decision="reject";
  expect(!!reviewedPair(field,atoms,id)).toBe(test==="verified");
});
