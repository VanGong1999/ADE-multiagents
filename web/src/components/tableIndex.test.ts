import {expect,it} from "vitest";
import type {Page} from "../api/types";
import {tableIndex,placeCells,displayRow} from "./tableIndex";

it("matches the export sheet order and distinguishes unread and blank cells",()=>{
  const page={page_index:2,atoms:[
    {kind:"table",atom_id:"b",reading_order:9},
    {kind:"table",atom_id:"a",reading_order:1},
    {kind:"cell",atom_id:"1",parent_id:"a",attributes:{row:0,col:2,content:"empty"}},
    {kind:"cell",atom_id:"2",parent_id:"a",attributes:{row:0,col:0,col_span:2,content:"text"},text:"编号"},
    {kind:"cell",atom_id:"3",parent_id:"a",attributes:{row:1,col:0,content:"conflict"},text:"123"},
    {kind:"cell",atom_id:"4",parent_id:"a",attributes:{row:1,col:1}},
  ]} as unknown as Page;
  const [a,b]=tableIndex([page]);
  expect(a).toMatchObject({sheet:"p3_t1",height:2,width:3,empty:1,read:1});
  expect(a!.rows.get(0)?.map(c=>c.atom_id)).toEqual(["2","1"]);
  expect(a!.pending.map(c=>c.atom_id)).toEqual(["3","4"]);
  expect(b?.sheet).toBe("p3_t2");
});

it("skips superseded tables and cells across the entire subtree",()=>{
  const page={page_index:0,atoms:[
    {kind:"table",atom_id:"hidden",parent_id:"block"},
    {kind:"block",atom_id:"block",attributes:{superseded_by:"new"}},
    {kind:"table",atom_id:"new"},
    {kind:"cell",atom_id:"old",parent_id:"new",attributes:{superseded_by:"fixed"}},
  ]} as unknown as Page;
  const [t,...rest]=tableIndex([page]);
  expect(rest).toHaveLength(0);
  expect(t).toMatchObject({sheet:"p1_t1",height:0,read:0});
});

it("leaves missing positions open without shifting units or duplicating spans",()=>{
  const page={page_index:0,atoms:[
    {kind:"table",atom_id:"t"},
    {kind:"cell",atom_id:"item",parent_id:"t",attributes:{row:0,col:0,row_span:2},text:"Item"},
    {kind:"cell",atom_id:"value",parent_id:"t",attributes:{row:0,col:1,col_span:2},text:"Results"},
    {kind:"cell",atom_id:"unit",parent_id:"t",attributes:{row:1,col:2},text:"mg"},
  ]} as unknown as Page;
  const {cells,height,width}=tableIndex([page])[0]!;
  const grid=placeCells(cells,height,width)!;
  expect(grid[1]!.map(c=>c?.text)).toEqual(["Item",undefined,"mg"]);
  expect(displayRow(grid[1]!,1).map(s=>[s.col,s.cell?.text])).toEqual([[1,undefined],[2,"mg"]]);
  expect(displayRow(grid[0]!,0)).toHaveLength(2);
  expect(placeCells([...cells,cells[0]!],height,width)).toBeNull();
  expect(placeCells(cells,9999999,width)).toBeNull();
  expect(placeCells([{...cells[0]!,attributes:{col:0}}],1,1)).toBeNull();
});

it("keeps unassigned text only with active conflicted cells of this table",()=>{
  const page={page_index:0,atoms:[
    {kind:"table",atom_id:"t",attributes:{straddling_lines:1}},
    {kind:"cell",atom_id:"a",parent_id:"t",attributes:{row:0,col:0,content:"conflict"}},
    {kind:"cell",atom_id:"b",parent_id:"t",attributes:{row:0,col:1,content:"text"}},
    {kind:"line",atom_id:"line",text:"unassigned",polygon:[[0,0],[3,0],[3,2],[0,2]]},
  ]} as unknown as Page;
  const index=(cells:string[])=>tableIndex([page],{t:{reported:1,incomplete:false,lines:[{line_id:"line",cells}]}})[0]!;
  expect(index(["a"]).unassigned[0]?.line.text).toBe("unassigned");
  expect(index(["b"])).toMatchObject({incomplete:true,unassigned:[]});
  expect(index(["a","missing"])).toMatchObject({incomplete:true,unassigned:[]});
  page.atoms[3]!.attributes={superseded_by:"new"};
  expect(index(["a"])).toMatchObject({incomplete:true,unassigned:[]});
});
