import {expect,it} from "vitest";
import {issuePages} from "./agentIssues";
import {digitMarks} from "./GrossReadings";

it("does not count a page twice in the issue total",()=>{
  const out=issuePages([{page_index:2,comparison:"conflict"},{page_index:3,comparison:"agree"}],
    new Map([[2,{numbers:3,different:0,equal:1,segments:4,single:0}]]),new Set([2,9]),new Map(),new Map());
  expect([...out.any]).toEqual([2]);
  expect([...out.regional]).toEqual([2]);
  expect([...out.segments]).toEqual([2]);
  expect([...out.numbers]).toEqual([2]);
  expect(out.text.size).toBe(0);
});
it("keeps fragments visible without turning a single reading into a dispute",()=>{
  const out=issuePages([{page_index:1},{page_index:2,comparison:"single_lineage"}],
    new Map([[1,{numbers:0,different:0,equal:0,segments:1,single:7}]]),new Set(),new Map(),new Map());
  expect([...out.any]).toEqual([1]);
  expect(out.text.size+out.numbers.size).toBe(0);
});
it("keeps missed handoffs distinct from OCR disagreement",()=>{
  const out=issuePages([{page_index:1,received:false},{page_index:2,comparison:"conflict"},
    {page_index:3,comparison:"optional_missing"},{page_index:4}],undefined,new Set(),new Map(),
    new Map([[4,[{engine:"E09",status:"failed",scope:null,page_index:4,observations:null,cache:null}]]]));
  expect([...out.incomplete]).toEqual([1,3,4]);
  expect([...out.text]).toEqual([2]);
  expect(out.any.size).toBe(4);
});
it("keeps punctuation and wrap marks aligned",()=>{
  const marks=digitMarks("12\n3.456.00",["123，458.00"]);
  expect(marks.filter(m=>m.kind==="different").map(m=>m.ch)).toEqual(["6"]);
  expect(marks.filter(m=>m.kind==="wrap")).toHaveLength(1);
  expect(marks.filter(m=>m.kind==="mark")).toHaveLength(2);
});
it("does not align the wrong columns after a dropped digit",()=>{
  expect(digitMarks("123.45",["13.45"]).filter(m=>m.kind==="different")).toHaveLength(5);
});

it("flags an inactive scoped check without treating unapproved pages as failures",()=>{
  const common={
    page_class:"scanned",layer:null,width_px:1200,height_px:1800,dpi:250,requested_dpi:250,
    layer_enabled:false,controls:false,content:"content",strategy:"standard",
    stats:{grid_count:null,ink_count:null,ink:null,contrast:null,edge_variance:null,median_ink_height:null},
  } as const;
  const routes=(["outside_input_scope","regional","scope_inactive"] as const).map((reason,page_index)=>({
    ...common,page_index,selected:["E10"],skipped:[{engine:"E02",reason}],
  }));
  const out=issuePages(routes.map(({page_index})=>({page_index})),undefined,new Set(),
    new Map(routes.map(row=>[row.page_index,row])),new Map());
  expect([...out.incomplete]).toEqual([2]);
  expect([...out.any]).toEqual([2]);
  expect(out.text.size+out.numbers.size).toBe(0);
});
