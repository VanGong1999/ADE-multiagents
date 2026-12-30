import {expect,it} from "vitest";
import {candidateLinks,signingExcerpt} from "./reviewCandidates";
import type {EvidenceReceipt} from "../api/types";

const raw="2032年7月4日";
const before="📄 签署日期（甲方）：";
const middle="，乙方（盖章）签署日期：";
const start=Array.from(before).length;
const next=start+raw.length+middle.length;
const a:[number,number]=[start,start+raw.length];
const b:[number,number]=[next,next+raw.length];
const hit:EvidenceReceipt["hits"][number]={
  text:before+raw+middle+raw,atom_id:"a",page_index:2,kind:"line",polygon:null,
  signing_spans:[a,b],
  signing_roles:[{primary:false,party_only:true,span:b},{primary:true,party_only:true,span:a}],
};
const item={atom_id:"a",source_field:{raw,normalized:"2032-07-04",unit:null}};
it("keeps separately labelled equal signings on one observed line",()=>{
  const options=candidateLinks(item,{hits:[hit],alternatives:[{atom_id:"a",raw,value:"2032-07-04"}]});
  expect(options.map(o=>[o.primary,o.span,o.partyOnly])).toEqual([[true,a,true],[false,b,true]]);
});
it("distinguishes a second signature without a calendar disagreement",()=>{
  const options=candidateLinks(item,{hits:[hit]});
  expect(options.map(o=>signingExcerpt(hit,o.raw,o.span)?.label)).toEqual(["签署日期（甲方）","乙方（盖章）签署日期"]);
});
it("never infers a role from a stale or incorrect offset",()=>{
  const [choice]=candidateLinks(item,{hits:[{...hit,signing_spans:[b]}]});
  expect(choice?.primary).toBe(false);
  expect(signingExcerpt(hit,raw,[start+1,a[1]+1])).toBeNull();
  expect(signingExcerpt(hit,raw)).toBeNull();
});
it("does not expose signing options outside the observed receipt",()=>{
  expect(candidateLinks(item,{hits:[{...hit,atom_id:"another"}]})).toEqual([]);
});
it("repeated receipt rows do not create extra votes",()=>{
  const alternatives=Array(4).fill({atom_id:"a",value:"2032-07-04",raw});
  expect(candidateLinks(item,{hits:[hit],alternatives})).toHaveLength(2);
});
