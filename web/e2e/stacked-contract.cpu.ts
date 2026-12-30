import {execFileSync} from "node:child_process";
import {expect,test,type Page,type TestInfo} from "@playwright/test";
import {login,state,uploadJob,waitJob} from "./helpers";

async function openDocument(page:Page,info:TestInfo,mismatch:boolean){
  page.setDefaultTimeout(10000);
  const s=state(),file=info.outputPath("stacked.pdf");
  execFileSync("../.venv/bin/python",["-c",`
from reportlab.pdfgen.canvas import Canvas
from omniocr.data_factory.synth import draw_text
from sys import argv
pdf=Canvas(argv[1],pagesize=(560,490),invariant=1)
pdf.setFillColorRGB(.05,.21,.22)
draw_text(pdf,45,422,"采购合同  /  技术服务",19)
pdf.line(45,397,513,397)
draw_text(pdf,45,364,"合同编号：DEMO-081",12)
for i,t in enumerate(["4.2 本合同价格（技术服务费用）为人民币（大写）","叁万壹仟元整","（￥31,000.00）（含税）${mismatch?"，其中不含税价为30000元，税额为800元。":""}"]):
 draw_text(pdf,45,300-i*26,t,14)
draw_text(pdf,45,175,"5.1 付款方式及交付日期按照附件约定执行。",13)
draw_text(pdf,45,38,"公开样例   /   金额核对",11)
pdf.showPage()
pdf.save()
`,file]);
  const id=await uploadJob(s.keys.operator,file,{
    schema:{template:"purchase_contract"},native_text:"auto",engines:["E09"],languages:"chi_sim",repair:"off"
  });
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  await login(page,s.keys.reviewer);
  await page.goto(s.base+"/app/#/jobs/"+id);
  await page.locator(".field-name .mono").filter({hasText:/^amount$/}).click();
  return id;
}

test("the contract role, spelling and figures survive extraction and review as separate citations", async({page},info)=>{
  await openDocument(page,info,false);
  const card=page.locator(".field-amount");
  await expect(card).toHaveAttribute("data-result","match");
  const head=card.getByRole("button",{name:/Price clause/});
  await head.click();
  await expect(head).toHaveAttribute("aria-pressed","true");
  await expect(head).toContainText("技术服务费用");
  await page.getByRole("button",{name:/Open field review.*amount/}).click();
  const panel=page.locator(".review-panel");
  const req=page.waitForResponse(resp=>resp.url().endsWith("/evidence/query"));
  await panel.getByRole("button",{name:"Load evidence"}).click();
  const body=await (await req).json();
  const c=body.cny_check;
  const ids=new Set([c.header_atom,c.words_atom,c.digits_atom]);
  expect(ids.size).toBe(3);
  expect(body.hits.filter((h:{atom_id:string})=>ids.has(h.atom_id))).toHaveLength(3);
  await page.getByRole("button",{name:"中文"}).click();
  const label=panel.getByRole("button",{name:/金额条款原文/});
  await label.click();
  await expect(label).toHaveAttribute("aria-pressed","true");
  await label.evaluate(el=>el.scrollIntoView({block:"center"}));
  await page.screenshot({path:info.outputPath("clause-zh.png")});
});

test("a conflicting tax breakdown takes priority over a matching spelling and a footer never votes",async({page},info)=>{
  await openDocument(page,info,true);
  const card=page.locator(".field-amount");
  await expect(card).toContainText("Sum differs from gross figures");
  await expect(page.locator(".source-reading")).toHaveCount(1);
  await page.getByRole("button",{name:/Open field review.*amount/}).click();
  const panel=page.locator(".review-panel");
  await panel.getByRole("button",{name:"Load evidence"}).click();
  const warning=panel.locator(".cny-check").first();
  await expect(warning).toHaveAttribute("data-result","mismatch");
  await expect(warning).toContainText("Check the net price plus tax");
  await expect(panel.getByRole("button",{name:"Accept",exact:true})).toBeDisabled();
  await page.getByRole("button",{name:"中文"}).click();
  await expect(warning).toContainText("合计与含税小写金额不符");
  const header=warning.locator(".price-header");
  await header.click();
  await header.evaluate(el=>el.scrollIntoView({block:"center"}));
  await page.screenshot({path:info.outputPath("tax-zh.png")});
});

test("a second reviewer can inspect the saved rationale before approval",async ({browser,page},info)=>{
  const s=state();
  const id=await openDocument(page,info,false);
  const note="复核条款标题及原件 <plain text>";
  const field=/Open field review.*amount/;
  await page.getByRole("button",{name:field}).click();
  const panel=page.locator(".review-panel");
  await panel.getByRole("button",{name:"Load evidence"}).click();
  await panel.getByLabel("Note",{exact:true}).fill(note);
  const submitted=page.waitForResponse(r=>r.url().endsWith("/decisions"));
  await panel.getByRole("button",{name:"Accept",exact:true}).click();
  expect((await (await submitted).json()).status).toBe("awaiting_second_review");
  const second=await browser.newPage({viewport:{width:1440,height:900},locale:"en-US"});
  try{
    second.setDefaultTimeout(10000);
    await login(second,s.keys.second!);
    await second.goto(s.base+"/app/#/jobs/"+id);
    await second.locator(".field-name .mono").filter({hasText:/^amount$/}).click();
    await second.getByRole("button",{name:field}).click();
    await expect(second.locator(".review-note")).toContainText(note);
    await expect(second.locator(".review-note plain")).toHaveCount(0);
    await second.getByRole("button",{name:"中文"}).click();
    await expect(second.locator(".review-note")).toContainText("备注");
  } finally {await second.close();}
});
