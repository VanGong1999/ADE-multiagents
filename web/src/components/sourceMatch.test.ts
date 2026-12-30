import {describe,expect,it} from "vitest";
import type {Atom,Page} from "../api/types";
import {resolveSource,selectionKey,type SourcePage,type SourceSelection} from "./sourceMatch";

const atom={atom_id:"l1",page_index:2,kind:"line",text:"总价 123",localization:"estimated",
  polygon:[[1,2],[7,2],[7,3],[1,3]]} as Atom;
const selected:SourceSelection={jobId:"j",documentId:"d",revision:1,filename:"contract.pdf",
  hit:{page:2,atom_id:"l1",before:"总价 ",match:"123",after:""}};
const page={page_index:2,width_px:10,height_px:12,render_artifact_id:"r",outcome:"ok",atoms:[atom]} as Page;
const data:SourcePage={document_id:"d",revision:1,page,
  image:{artifact_id:"r",width_px:10,height_px:12,coordinate_space:"original_render_px"}};

describe("batch source selection",()=>{
  it("separates identical names, readings and atom IDs across jobs",()=>{
    expect(selectionKey(selected)).not.toEqual(selectionKey({...selected,jobId:"j2"}));
    expect(resolveSource(selected,data)).toEqual({kind:"line",localization:"estimated",polygon:atom.polygon});
  });
  it("refuses unrelated, hidden or replaced sources before requesting image bytes",()=>{
    for(const wrong of [{revision:2},{document_id:"other"},{image:{...data.image,artifact_id:null}},
      {image:{...data.image,width_px:20}},{image:{...data.image,coordinate_space:"pdf"}},
      {page:{...page,page_index:0}},{page:{...page,outcome:"failed"}},{page:{...page,atoms:[]}},
      {page:{...page,atoms:[{...atom,text:"总价 456"}]}},
      {page:{...page,atoms:[{...atom,attributes:{superseded_by:"l2"}}]}}])
      expect(resolveSource(selected,{...data,...wrong})).toBeNull();
  });
  it("falls back to the entire page without inventing a location",()=>{
    for(const change of [{localization:"unavailable"},{polygon:null},{polygon:[[12,4],[4,5],[1,1]] as Atom["polygon"]}])
      expect(resolveSource(selected,{...data,page:{...page,atoms:[{...atom,...change}]}}))
        .toEqual({kind:"line",localization:"unavailable",polygon:null});
  });
});
