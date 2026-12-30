import {createElement} from "react";
import {renderToStaticMarkup} from "react-dom/server";
import {afterEach,expect,it,vi} from "vitest";
import {I18nProvider} from "../i18n";
import type {JobDetail} from "../api/types";
import {currentSteps,RunProgress} from "./RunProgress";

afterEach(()=>vi.unstubAllGlobals());
const nodes=[
  {node_id:"inspect",status:"succeeded",attempt:1,error_code:null},
  {node_id:"recognize",status:"failed",attempt:2,error_code:"POLICY_DENIED"},
  {node_id:"recognize",status:"failed",attempt:1,error_code:"LEASE_EXPIRED"},
  {node_id:"recognize.retry",stage:"recognize",status:"skipped",attempt:1,error_code:null},
];
const job:JobDetail={job_id:"job_panel",document_id:"doc_a",nodes,profile:"cpu",filename:"<img> & co.pdf",
  status:"failed",stop_reason:"authorization",error_code:"POLICY_DENIED",result_revision:null,
  created_at:"2026-01-01T12:00:00Z",updated_at:"2026-01-01T12:00:01Z",budget:{limit_units:80,used_units:0},
  last_event_id:5,stop_detail:{attempt:2,stage:"recognize",category:"grant_changed"}};
function render(locale:string,data:JobDetail,mayUpload=false){
  vi.stubGlobal("sessionStorage",{getItem:()=>locale});
  vi.stubGlobal("document",{documentElement:{}});
  return renderToStaticMarkup(createElement(I18nProvider,{children:createElement(RunProgress,{job:data,open:()=>{},mayUpload})}));
}
it("shows the latest attempt without hiding a separate retry branch",()=>{
  expect(currentSteps(nodes).map(n=>n.attempt)).toEqual([1,2,1]);
  expect(currentSteps([...nodes].reverse()).find(n=>n.node_id==="recognize")?.attempt).toBe(2);
});
it.each(["en","zh-CN"])("localizes a real denial, escapes names and respects import permission (%s)",locale=>{
  const html=render(locale,job);
  expect(html).toContain(locale==="en"?"Submission access changed":"提交权限已失效");
  expect(html).toContain(locale==="en"?"1 of 3 steps succeeded":"已成功 1 / 3 步");
  expect(html).toContain("&lt;img&gt; &amp; co.pdf");
  expect(html).not.toContain("#/upload");
  expect(html).not.toContain("LEASE_EXPIRED");
});
it("retains the batch and permits a fresh upload after a cancellation",()=>{
  const html=render("en",{...job,batch_id:"batch_123",status:"cancelled",stop_detail:undefined,error_code:null,stop_reason:"cancelled"},true);
  expect(html).toContain("#/jobs/batch/batch_123");
  expect(html).toContain("#/upload");
  expect(html).not.toContain("Inspect failed step");
});
it("queued work has no failure action or upload shortcut",()=>{
  const html=render("zh-CN",{...job,status:"queued",stop_detail:undefined,nodes:[],error_code:null},true);
  expect(html).not.toContain("查看失败步骤");
  expect(html).not.toContain("#/upload");
});
