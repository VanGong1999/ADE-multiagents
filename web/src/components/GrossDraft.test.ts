import {it,expect} from "vitest";
import {grossDraft} from "./GrossDraft";
import {reviewedGross} from "./SourceLines";
import type {Atom,Evidence,Field,EvidenceReceipt,GrossDraft} from "../api/types";

const original:GrossDraft={atoms:["a","b"],raw:"17,720.00",value:"17720.00"};
function example(){
  const row={symbol:"￥",digits:original.raw,words:"壹万柒仟柒佰贰拾元整"};
  const band={computed:original.value,digits:row.digits,engine:"E10",status:"match",role:"gross",corroborated_atom:"b",
    comparison_rows:{status:"same_digits",atom_id:"b",readings:[
      {...row,engine:"E09",words_unreadable:true},{...row,engine:"E10"},{...row,engine:"E10",regional:true}
    ]}};
  const line={kind:"line",page_index:1,polygon:[[1,1],[5,1],[5,4],[1,4]]};
  return {revision:3,coverage:{complete:true},gross_selection:structuredClone(original),hits:[
    {...line,atom_id:"a",gross_draft:structuredClone(original),price_band:band,text:"本合同价格为人民币（大写）壹万柒仟柒佰贰拾元整"},
    {...line,atom_id:"b",text:"（￥17,720.00）（含税）"}
  ]} as unknown as EvidenceReceipt;
}
it.each(["ok","partial","page","revision","original","draft","new_request","reorder","engine","regional","ambiguous","extra","unknown","different"])("checks fresh source lines %s",change=>{
  const r=example(), lead=r.hits[0]!, end=r.hits[1]!, rows=lead.price_band!.comparison_rows!.readings;
  if(change==="partial")r.coverage!.complete=false;
  if(change==="page")end.page_index++;
  if(change==="revision")r.revision++;
  if(change==="original")end.text="￥17721.00";
  if(change==="draft")r.gross_selection!.value="17721.00";
  if(change==="new_request")delete r.gross_selection;
  if(change==="reorder")r.hits.reverse();
  if(change==="engine")rows[0]!.engine="E10";
  if(change==="regional")rows[2]!.regional=false;
  if(change==="ambiguous")rows[1]!.ambiguous=true;
  if(change==="extra")r.hits.push({...end});
  if(change==="unknown")rows[0]!.section_unclear=true;
  if(change==="different")rows[0]!.digits="17,729.00";
  expect(grossDraft(r,3,original)).toEqual(change==="ok"?original:null);
});
it.each(["approved","hidden","changed","wrong_doc","wrong_clause","rejected"])("checks approved locations %s",change=>{
  const id={document_id:"doc",revision:3};
  const atoms=new Map(example().hits.map((hit,i)=>[hit.atom_id,{...hit,text_span:[i*60,i*60+hit.text.length]} as Atom]));
  const ref=(atom_id:string,text_span:number[])=>({...id,atom_id,page_index:1,text_span} as Evidence);
  const field={unit:"CNY",reasons:[],normalized:original.value,evidence:[ref("b",[62,71])],review:{
    decision:"correct",gross_clause:ref("a",atoms.get("a")!.text_span!),gross_selection:original,
  }} as unknown as Field;
  if(change==="hidden")field.reasons.push("REDACTED_BY_ACL");
  if(change==="changed")field.normalized="17820.00";
  if(change==="wrong_doc")field.evidence[0]!.document_id="new";
  if(change==="wrong_clause")field.review!.gross_clause!.revision=4;
  if(change==="rejected")field.review!.decision="reject";
  expect(!!reviewedGross(field,atoms,id)).toBe(change==="approved");
});
