import {execFileSync} from "node:child_process";
import {expect,test,type Page,type TestInfo} from "@playwright/test";
import {login,state,uploadJob,waitJob} from "./helpers";

async function openContract(page:Page,info:TestInfo,signatures:string[],clause:string){
  const s=state(),file=info.outputPath("signatures.pdf");
  execFileSync("../.venv/bin/python",["-c",`
from reportlab.pdfgen.canvas import Canvas
from omniocr.data_factory.synth import draw_text
import sys,json
doc=Canvas(sys.argv[1],pagesize=(580,440),invariant=1)
for title,lines in [
 ("服务协议",["合同编号：FH-2041-063","签订日期：2041年5月4日",sys.argv[3],"双方签字盖章后生效。"]),
 ("双方签署",json.loads(sys.argv[2]))
]:
 doc.setFillColorRGB(.03,.21,.22)
 draw_text(doc,45,390,title,19)
 doc.line(45,370,535,370)
 for i,line in enumerate(lines):
  draw_text(doc,45,316-i*60,line,16)
 draw_text(doc,45,38,"演示样张   /   签署与计价",11)
 doc.showPage()
doc.save()
`,file,JSON.stringify(signatures),clause]);
  const id=await uploadJob(s.keys.operator,file,{
    schema:{template:"purchase_contract"},native_text:"auto",engines:["E09"],languages:"chi_sim",repair:"off"
  });
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  await login(page,s.keys.reviewer);
  await page.goto(s.base+"/app/#/jobs/"+id+"/timeline");
  await expect(page.getByRole("region",{name:"Signatory needs review"})).toBeVisible();
}

test("same-page signatures have separate evidence anchors and fail closed on a missing row",async({page},info)=>{
  await openContract(page,info,["甲方（盖章）","授权代表（签字）：","乙方（盖章）","授权代表（签字）："],"单价按实结算");
  const reads:string[]=[],writes:string[]=[];
  page.on("request",req=>{
    if(req.method()==="POST" && /\/(claim|decisions)$/.test(req.url()))writes.push(req.url());
    if(req.url().endsWith("/evidence/query"))reads.push(req.postDataJSON().query.atoms[0]);
  });
  await page.getByRole("button",{name:"中文"}).click();
  const card=page.getByRole("region",{name:"签署人待复核"});
  await card.getByRole("button",{name:/审核签署人/}).click();
  const panel=page.locator(".review-panel");
  await expect(panel).toHaveAttribute("aria-label","field:signer");
  const slots=panel.locator('[data-hint="slot"]');
  await expect(slots).toHaveCount(2);
  for(const button of await slots.all()){
    await button.click();
    await expect(button).toHaveAttribute("aria-pressed","true");
    await expect(panel.locator(".page-clues [aria-pressed=true]")).toHaveCount(1);
    await expect(panel.locator(".hits li[data-current=true]")).toContainText("授权代表");
    await expect(page.locator(".wb-canvas img")).toHaveAttribute("alt",/2/);
    await expect(page.locator(".evidence-lens")).toBeVisible();
    await expect(panel.locator('[id^="rv-value-"]')).toHaveValue("");
  }
  expect(new Set(reads).size).toBe(2);
  await panel.locator(".page-clues").evaluate(el=>el.scrollIntoView({block:"start"}));
  await page.screenshot({path:info.outputPath("slots.png")});
  await page.route("**/evidence/query",async route=>{
    const response=await route.fetch();
    const body=await response.json();
    const data=body.data??body;
    data.hits=data.hits.filter((h:{atom_id:string})=>h.atom_id!==reads[0]);
    await route.fulfill({response,json:body});
  },{times:1});
  await slots.first().click();
  await expect(panel.getByRole("alert")).toContainText("未能核对");
  await expect(panel.locator(".hits")).toHaveCount(0);
  await page.getByRole("button",{name:"返回 ADE 流程"}).click();
  await page.getByRole("button",{name:/复核总价/}).click();
  await expect(panel.locator(".page-clues")).toContainText("计价方式");
  expect(writes).toEqual([]);
});

test("compare two signatories and inspect a rate formula without adopting a total",async({page},info)=>{
  await openContract(page,info,["甲方签署人：刘洋","乙方签约人：潘宁"],"合同金额为服务费乘以约定费率");
  await page.getByRole("button",{name:"中文"}).click();
  const card=page.getByRole("region",{name:"签署人待复核"});
  await expect(card.locator("mark")).toHaveText(["刘洋","潘宁"]);
  await card.locator(".source-reading > button").last().click();
  await expect(page.locator(".wb-canvas img")).toHaveAttribute("alt",/2/);
  const amount=page.getByRole("region",{name:"总价待复核"});
  await expect(amount).toContainText("计价方式");
  await amount.locator(".source-reading > button").click();
  await expect(page.locator(".wb-canvas img")).toHaveAttribute("alt",/1/);
  await card.evaluate(el=>el.scrollIntoView({block:"start"}));
  await page.screenshot({path:info.outputPath("formula.png")});
  await amount.getByRole("button",{name:/复核总价/}).click();
  await expect(page.locator(".review-panel")).toHaveAttribute("aria-label","field:amount");
  await page.getByRole("button",{name:"返回 ADE 流程"}).click();
  await expect(card).toContainText("检出多个姓名");
});
