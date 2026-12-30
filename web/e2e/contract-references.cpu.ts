import {execFileSync} from "node:child_process";
import {readFileSync} from "node:fs";
import {expect,test} from "@playwright/test";
import {api,login,state,uploadJob,waitJob} from "./helpers";
import type {Entry,Source} from "../src/pages/referenceScore";

test("independent contract entries, page coverage, third-person resolution and export",async({page,browser},info)=>{
  page.setDefaultTimeout(12000);
  const s=state(), key=s.keys.operator, file=info.outputPath("purchase-2040.pdf");
  execFileSync("../.venv/bin/python",["-c",`
from reportlab.pdfgen.canvas import Canvas
from omniocr.data_factory.synth import draw_text
from sys import argv
pdf=Canvas(argv[1],pagesize=(512,390),invariant=1)
for n,title in enumerate(("设备采购合同","附件   交付与验收"),1):
 pdf.setFillColorRGB(.03,.22,.24)
 draw_text(pdf,38,334,title,21)
 pdf.line(38,310,474,310)
 if n==1:
  draw_text(pdf,38,262,"合同编号：HT-2040-81",14)
  draw_text(pdf,38,219,"合同总金额：7000.00元",14)
  draw_text(pdf,38,161,"价款已包含运输及安装费用。交付标准详见附件。",13)
  draw_text(pdf,38,112,"签署人：＊＊＊",13)
 else:
  draw_text(pdf,38,262,"交货后五个工作日内进行验收。",14)
 draw_text(pdf,38,36,"评测示例   /   第 "+str(n)+" 页",10)
 pdf.showPage()
pdf.save()
`,file]);
  const id=await uploadJob(key,file,{schema:{template:"purchase_contract"},engines:["E09"],
    languages:"chi_sim",native_text:"auto",repair:"off"},"reference-workbench-120");
  expect(await waitJob(key,id)).toBe("succeeded");
  const {batch_id}=await api<{batch_id:string}>(key,"GET","/api/v1/jobs/"+id);
  const url=s.base+"/app/#/jobs/batch/"+batch_id;
  await login(page,s.keys.reviewer);
  await page.goto(url);
  await page.getByRole("link",{name:"Contract labels"}).click();
  const form=page.locator(".reference-entry");
  await expect(form.locator("select")).toHaveCount(6);
  await expect(form.locator("input")).toHaveCount(0);
  for (const [name,value] of Object.entries({contract_no:"HT-2040-81",party_a:"",party_b:"",amount:"7000.00",sign_date:"",signer:""})) {
    const field=form.locator(".reference-field").filter({has:page.locator('select[name="'+name+'"]')});
    await field.locator("select").selectOption(value?"value":name==="signer"?"unclear":"absent");
    if (value) await field.locator("input").fill(value);
  }
  const submit=form.getByRole("button",{name:"Submit labels"});
  await expect(submit).toBeDisabled();
  await expect(page.locator(".reference-reader")).toContainText("Loaded 1/2");
  await page.getByRole("button",{name:"Next page"}).click();
  await submit.click();
  await page.locator("dialog[open] .primary").click();
  await expect(form).toContainText("Submitted by me");
  const second=s.keys.second!;
  const {items}=await api<{items:Entry[]}>(second,"GET","/api/v1/batches/"+batch_id+"/references");
  const path="/api/v1/documents/"+items[0]!.id+"/reference";
  const blind=await api<Source>(second,"GET",path);
  expect(blind.conflicts).toEqual({});
  expect(blind.score).toBeNull();
  const absent={state:"absent"};
  await api(second,"POST",path,{action:"label",revision_sha256:blind.revision_sha256,inspected:[1,2],answers:{
    contract_no:{state:"value",value:"HT-2040-81",page:1},party_a:absent,party_b:absent,
    amount:{state:"value",value:"700.00",page:1},sign_date:absent,signer:{state:"unclear"}}});
  const judge=await browser.newPage({viewport:{width:1440,height:900},locale:"en-US"});
  try {
    judge.setDefaultTimeout(12000);
    await login(judge,key);
    await judge.goto(url+"/references");
    await expect(judge.locator(".reference-field")).toHaveCount(1);
    await judge.locator(".reference-choice").filter({hasText:"7000.00"}).click();
    await expect(judge.locator(".reference-reader")).toContainText("Loaded 1/2");
    await judge.getByRole("button",{name:"中文"}).click();
    await judge.screenshot({path:info.outputPath("labels.png"),animations:"disabled"});
    await judge.locator(".reference-reader").getByRole("button",{name:"下一页"}).click();
    const resolve=judge.getByRole("button",{name:"提交标注"});
    await expect(resolve).toBeEnabled();
    await resolve.click();
    await judge.locator("dialog[open] .primary").click();
    await expect(judge.locator(".reference-breakdown")).toContainText("合同金额");
    await expect(judge.locator(".reference-metrics")).toContainText("2 / 2");
    await judge.locator(".reference-controls .primary").click();
    const downloaded=judge.waitForEvent("download");
    await judge.locator("dialog[open] .primary").click();
    const labels=JSON.parse(readFileSync(await (await downloaded).path(),"utf8"));
    expect(Object.values(labels)).toEqual([{contract_no:"HT-2040-81",party_a:null,party_b:null,
      amount:"7000.00",sign_date:null}]);
  } finally {await judge.close();}
});

test("export binds displayed source ids when a second upload joins the batch",async({page},info)=>{
  const s=state(), key=s.keys.operator, batch="reference-selection-120";
  const add=async(no:number)=>{
    const file=info.outputPath("order-"+no+".pdf");
    execFileSync("../.venv/bin/python",["-c",`
from reportlab.pdfgen.canvas import Canvas
from omniocr.data_factory.synth import draw_text
from sys import argv
c=Canvas(argv[1],pagesize=(505,340),invariant=1)
draw_text(c,30,260,"合同编号：EX-"+argv[2],16)
c.showPage()
c.save()
`,file,String(no)]);
    return uploadJob(key,file,{schema:{template:"purchase_contract"},engines:["E09"],
      languages:"chi_sim",native_text:"auto",repair:"off"},batch);
  };
  const first=await add(410);
  expect(await waitJob(key,first)).toBe("succeeded");
  const {batch_id}=await api<{batch_id:string}>(key,"GET","/api/v1/jobs/"+first);
  const route="/api/v1/batches/"+batch_id+"/references";
  const {items}=await api<{items:Entry[]}>(key,"GET",route);
  const path="/api/v1/documents/"+items[0]!.id+"/reference";
  const {revision_sha256}=await api<Source>(s.keys.reviewer,"GET",path);
  const absent={state:"absent"};
  for (const actor of [s.keys.reviewer,s.keys.second!]) {
    await api(actor,"POST",path,{action:"label",revision_sha256,inspected:[1],answers:{
      contract_no:{state:"value",value:"EX-410",page:1},party_a:absent,party_b:absent,
      amount:absent,sign_date:absent,signer:absent}});
  }
  await login(page,key);
  await page.goto(s.base+"/app/#/jobs/batch/"+batch_id+"/references");
  const download=page.locator(".reference-controls .primary");
  await expect(download).toBeEnabled();
  await add(411);
  await download.click();
  const posted=page.waitForResponse(r=>r.url().endsWith(route+"/export"));
  await page.locator("dialog[open] .primary").click();
  const reply=await posted;
  expect(reply.request().postDataJSON()).toEqual([items[0]!.id]);
  expect(reply.status()).toBe(409);
  await expect(page.locator(".references [role=alert]")).toContainText("REFERENCE_CHANGED");
  await page.locator(".reference-controls button").nth(2).click();
  await expect(page.locator(".reference-workspace nav button")).toHaveCount(2);
  await expect(page.locator(".references [role=alert]")).toHaveCount(0);
  await expect(download).toBeDisabled();
});
