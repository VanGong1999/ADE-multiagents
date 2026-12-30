import {createElement} from "react";
import {renderToStaticMarkup} from "react-dom/server";
import {afterEach,expect,it,vi} from "vitest";
import {I18nProvider} from "../i18n";
import {GapCoverage} from "./GapCoverage";

afterEach(()=>vi.unstubAllGlobals());
const rows=[
  {page_index:0,total:3,tried:3,recovered:3,retried:0,recovered_on_retry:0},
  {page_index:2,total:8,tried:7,recovered:4,retried:3,recovered_on_retry:1},
  {page_index:4,total:4,tried:2,recovered:1,retried:1,recovered_on_retry:0},
];
function render(locale:string,pages?:typeof rows){
  vi.stubGlobal("sessionStorage",{getItem:()=>locale});
  vi.stubGlobal("document",{documentElement:{}});
  return renderToStaticMarkup(createElement(I18nProvider,{children:createElement(GapCoverage,{
    report:pages?{pages}:undefined,sources:new Set([0,2]),onPage:()=>{}
  })}));
}
it("preserves the historical view when counts are absent",()=>{
  expect(render("en")).toBe("");
  expect(render("zh-CN",[])).toBe("");
});
it("opens the most unresolved page first without changing the trace",()=>{
  const html=render("en",rows);
  expect(html.indexOf("Page 3")).toBeLessThan(html.indexOf("Page 5"));
  expect(html.indexOf("Page 5")).toBeLessThan(html.indexOf("Page 1"));
  expect(html.match(/disabled/g)).toHaveLength(1);
  expect(rows[0]?.page_index).toBe(0);
});
it("counts distinct regions separately from retries",()=>{
  const html=render("zh-CN",rows);
  expect(html).toContain("共 15 处");
  expect(html.match(/<dd>\d+<\/dd>/g)).toEqual(["<dd>8</dd>","<dd>4</dd>","<dd>3</dd>"]);
  expect(html).toContain("4 处进行了二次复读，新增采纳 1 处");
});
it("omits second pass information if every gap was recovered on the first pass",()=>{
  expect(render("en",rows.slice(0,1))).not.toContain("second pass");
});
