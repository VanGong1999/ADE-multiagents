import {describe,expect,it} from "vitest";
import type {Atom,Page} from "../api/types";
import {documentEvidence,transcriptRows} from "./evidenceIndex";
const a=(atom_id:string,kind:string,text:string,parent_id:string|null=null,attributes={})=>
  ({atom_id,kind,text,parent_id,attributes,localization:"native"} as Atom);
const p=(...atoms:Atom[])=>({atoms,outcome:"ok"} as Page);

describe("cross-page document evidence",()=>{
  it("keeps repeated source regions and suppresses stale and container text",()=>{
    const pages=[p(a("x","block","总价"),a("a","line","总 价１２"),a("old","block","总价",null,{superseded_by:"x"}),a("stale","line","总价12","old")),
      p(a("b","block","总价12",null,{text_unit:true}),a("c","word","总价12","b"))];
    expect(documentEvidence(pages,"all","总价12").map(x=>x.atom.atom_id)).toEqual(["a","b"]);
    expect(documentEvidence(pages,"all","  ")).toEqual([]);
  });
  it("includes only confirmed chart regions and their linked captions",()=>{
    const pages=[p(a("plot","figure","",null,{chart:true}),a("cap","caption","Q1","plot"),
      a("pic","figure",""),a("other","caption","Q1","pic"),a("loose","caption","Q1"))];
    expect(documentEvidence(pages,"charts","").map(x=>x.atom.atom_id)).toEqual(["plot","cap"]);
    expect(documentEvidence(pages,"charts","q1").map(x=>x.related?.atom_id)).toEqual(["plot"]);
  });
  it("uses an explicit parent link for figure navigation",()=>{
    const pages=[p(a("fig","figure",""),a("cap","caption","","fig"),a("l","line","Figure 1","cap"),a("other","caption","Figure 2"))];
    expect(documentEvidence(pages,"visual","figure").map(x=>x.related?.atom_id)).toEqual(["fig",undefined]);
    expect(documentEvidence(pages,"all","Figure 1")).toHaveLength(1);
  });
  it("does not promote a clue to a signer or amount",()=>{
    const pages=[p(a("stamp","stamp",""),a("name","line","授权代表"),a("money","line","分期付款"),a("s","signature",""))];
    expect(documentEvidence(pages,"signing","").map(x=>x.atom.atom_id)).toEqual(["stamp","name","s"]);
    expect(documentEvidence(pages,"price","").map(x=>x.atom.atom_id)).toEqual(["money"]);
  });
});

it("places direct cells by stream offset and keeps only the child when a line exists",()=>{
  const cell:Atom={...a("cell","cell","💱13","grid",{content:"text"}),candidate_ids:["c"],text_span:[4,7]};
  const grid=a("grid","table","");
  const lines:Atom[]=[{...a("head","line","tax"),text_span:[0,3]},{...a("total","line","14"),text_span:[8,10]}];
  expect(transcriptRows(p(...lines,grid,cell)).map(x=>x.text)).toEqual(["tax","💱13","14"]);
  const inner={...cell,kind:"line",atom_id:"line",parent_id:"cell",reading_order:1};
  expect(transcriptRows(p(grid,cell,inner))).toEqual([inner]);
  expect(transcriptRows(p({...grid,attributes:{superseded_by:"g2"}},cell,inner))).toEqual([]);
  expect(transcriptRows(p(grid,{...cell,text_span:null}))).toEqual([]);
});
