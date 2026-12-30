import {createElement} from "react";
import {renderToStaticMarkup} from "react-dom/server";
import {afterEach,expect,it,vi} from "vitest";
import {I18nProvider} from "../i18n";
import {RepairLimits} from "./AgentFlow";

afterEach(()=>vi.unstubAllGlobals());
const counts={agent:11,region:3,page:0,job:0,deadline:1};
function render(locale:string,limits?:typeof counts,review?:()=>void){
  vi.stubGlobal("sessionStorage",{getItem:()=>locale});
  vi.stubGlobal("document",{documentElement:{}});
  return renderToStaticMarkup(createElement(I18nProvider,{children:createElement(RepairLimits,{limits,review})}));
}
it("leaves old traces and empty counters alone",()=>{
  expect(render("en")).toBe("");
  expect(render("en",{agent:0,region:0,page:0,job:0,deadline:0})).toBe("");
});
it("does not show zero categories or an unavailable review shortcut",()=>{
  const html=render("zh-CN",counts);
  expect(html).toContain("15 项复读受限");
  expect(html).toContain("智能体调用上限");
  expect(html).not.toContain("单页调用上限");
  expect(html).not.toContain("<button");
});
it("links to the existing reviewer scope and counts distinct issues",()=>{
  const html=render("en",{...counts,page:2,job:5},()=>{});
  expect(html).toContain("Reread limits reached · 22");
  expect(html).toContain("Open review items");
  expect(html).toContain("Task budget");
  expect(html).toContain("Page calls");
});
