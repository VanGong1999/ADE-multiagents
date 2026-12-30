import {expect,it} from "vitest";
import type {Page,Reading} from "../api/types";
import {lineReadings} from "./readingRows";

const line:Reading={candidate_id:"one",page_index:0,granularity:"line",localization:"native",polygon:null,
  text:"Invoice: 985",engine_id:"E09",raw_artifact_id:"raw",attempt_id:"a1"};
const word:Reading={...line,granularity:"word",candidate_id:"w",parent_candidate_id:"one",text:"985"};
const page={page_index:0,render_artifact_id:"image",atoms:[
  {kind:"line",page_index:0,atom_id:"row",candidate_ids:["one","two"]},
]} as Page;
const peer={...line,candidate_id:"two",engine_id:"PDF_TEXT",text:"Invoice: 905"};
it("keeps words attached to their engine even if the displayed OCR reading differs",()=>{
  const [row]=lineReadings({pages:[page],candidates:[peer,line,word]});
  expect(row?.words?.get("one")).toEqual([word]);
  expect(row?.words?.has("two")).toBe(false);
  expect(row?.kind).toBe("numbers");
  expect(row?.comparable).toHaveLength(2);
});
it("does not reconstruct missing or unrelated word links from geometry or text",()=>{
  for(const bad of [{page_index:1},{engine_id:"other"},{attempt_id:"b"},{raw_artifact_id:"new"},
    {parent_candidate_id:null},{parent_candidate_id:"absent"},{raw_artifact_id:null}]){
    const [row]=lineReadings({pages:[page],candidates:[line,{...word,...bad}]});
    expect(row?.words).toBeUndefined();
  }
});
it("withholds the word drilldown for a whole row associated with multiple cells",()=>{
  const split={...page,atoms:[...page.atoms,{...page.atoms[0]!,atom_id:"next"}]};
  expect(lineReadings({pages:[split],candidates:[line,word]}).every(r=>!r.words)).toBe(true);
});
