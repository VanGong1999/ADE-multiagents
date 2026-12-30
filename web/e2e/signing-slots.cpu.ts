import {execFileSync} from "node:child_process";
import {expect,test} from "@playwright/test";
import {login,state,uploadJob,waitJob} from "./helpers";

test("distinguish the contract date from two signatures on one printed line",async({page},info)=>{
  const s=state(),file=info.outputPath("signatures.pdf");
  execFileSync("../.venv/bin/python",["-c",`
from reportlab.pdfgen.canvas import Canvas
from omniocr.data_factory.synth import draw_text
from sys import argv
pdf=Canvas(argv[1],pagesize=(615,420),invariant=1)
pdf.setFillColorRGB(.03,.21,.22)
draw_text(pdf,40,365,"采购合同  /  签署页",20)
pdf.line(40,347,575,347)
draw_text(pdf,40,308,"合同编号：DEMO-088",14)
draw_text(pdf,40,253,"本合同签订日期：2028年4月16日",15)
draw_text(pdf,40,203,"甲方签约时间：2028年4月12日  乙方签署日期：2028年4月15日",15)
draw_text(pdf,40,153,"签约日期：2028年4月",15)
draw_text(pdf,40,44,"演示样张  /  核查合同与各方签署日期",11)
pdf.showPage()
pdf.save()
`,file]);
  const id=await uploadJob(s.keys.operator,file,{
    schema:{template:"purchase_contract"},native_text:"auto",engines:["E09"],languages:"chi_sim",repair:"off"
  });
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  await login(page,s.keys.reviewer);
  await page.goto(s.base+"/app/#/jobs/"+id+"/reviews");
  await page.getByRole("button",{name:"sign_date",exact:true}).click();
  const panel=page.locator(".review-panel");
  await panel.getByRole("button",{name:"Load evidence"}).click();
  const links=panel.locator(".candidate-links");
  await expect(links.locator("button")).toHaveCount(4);
  await expect(links.locator('[data-date="partial"]')).toHaveCount(1);
  await expect(links.locator('[data-date="different"]')).toHaveCount(2);
  await expect(panel.locator(".signing-line mark")).toHaveText("2028年4月16日");
  for(const [label,raw] of [["甲方签约时间","2028年4月12日"],["乙方签署日期","2028年4月15日"]] as const){
    await links.locator("button").filter({hasText:label}).click();
    await expect(links.locator('[aria-pressed="true"]')).toHaveCount(1);
    await expect(panel.locator(".signing-line mark")).toHaveText(raw);
    await expect(panel.getByLabel("Corrected value")).toHaveValue("");
  }
  await page.getByRole("button",{name:"中文"}).click();
  await links.evaluate(el=>el.scrollIntoView({block:"center"}));
  await page.screenshot({path:info.outputPath("signatures-zh.png")});
});

test("inspect two independently cited pages from the ADE date handoff",async({page},info)=>{
  test.skip(!process.env.OMNIOCR_E2E_PPV5,"Local PP-OCRv5 models required");
  const s=state(),file=info.outputPath("two-days.pdf");
  execFileSync("../.venv/bin/python",["-c",`
from reportlab.pdfgen.canvas import Canvas
from omniocr.data_factory.synth import draw_text
from sys import argv
pdf=Canvas(argv[1],pagesize=(468,432),invariant=1)
for i,day in enumerate(["15","18"]):
    pdf.setFillColorRGB(.03,.21,.22)
    draw_text(pdf,35,383,"签约材料  /  签署页 0"+str(i+1),18)
    pdf.line(35,365,422,365)
    draw_text(pdf,35,285,"签署日期：2027年11月"+day+"日",18)
    draw_text(pdf,35,33,"样张  /  核对两页原文",11)
    pdf.showPage()
pdf.save()
`,file]);
  const id=await uploadJob(s.keys.operator,file,{
    schema:{template:"purchase_contract"},native_text:"off",engines:["E10","E09"],
    mode:"audit",languages:"chi_sim",repair:"auto",dpi:200,high_res_roi:true,
  });
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  await login(page,s.keys.reviewer);
  await page.goto(s.base+"/app/#/jobs/"+id+"/timeline");
  const route=page.locator(".agent-flow .price-route").filter({hasText:"Signing date"});
  await route.getByRole("button",{name:"Review signing date"}).click();
  const panel=page.locator(".review-panel");
  await panel.getByRole("button",{name:"Load evidence"}).click();
  const checks=panel.locator(".signing-checks button");
  await expect(checks).toHaveCount(2);
  await checks.nth(1).click();
  const hit=panel.locator('.hits li[data-current="true"]');
  await expect(hit.locator(".date-band")).toContainText("2027-11-18");
  await expect(checks.nth(1)).toHaveAttribute("aria-pressed","true");
  await hit.getByRole("button",{name:"View 400 DPI input"}).click();
  await expect.poll(()=>hit.locator(".band-proof img").evaluate((i:HTMLImageElement)=>i.naturalWidth)).toBe(2600);
  await page.getByRole("button",{name:"中文"}).click();
  await checks.first().evaluate(el=>el.scrollIntoView({block:"center"}));
  await page.screenshot({path:info.outputPath("rereads-zh.png")});
});

test("correct a conflicting date from the second page and keep its evidence visible",async({page},info)=>{
  test.skip(!process.env.OMNIOCR_E2E_PPV5,"Local PP-OCRv5 models required");
  const s=state(),file=info.outputPath("resolution.pdf");
  execFileSync("../.venv/bin/python",["-c",`
from reportlab.pdfgen.canvas import Canvas
from omniocr.data_factory.synth import draw_text
from sys import argv
pdf=Canvas(argv[1],pagesize=(495,468),invariant=1)
for i,day in enumerate(["20","23"]):
    pdf.setFillColorRGB(.03,.21,.22)
    draw_text(pdf,35,401,"合同签署记录  /  0"+str(i+1),18)
    pdf.line(35,375,442,375)
    draw_text(pdf,35,296,"签约日期：2028年12月"+day+"日",18)
    draw_text(pdf,35,51,"演示文件  /  核实签约日后提交",12)
    pdf.showPage()
pdf.save()
`,file]);
  const id=await uploadJob(s.keys.operator,file,{
    schema:{template:"purchase_contract"},native_text:"off",engines:["E10"],
    mode:"audit",languages:"chi_sim",repair:"auto",dpi:200,high_res_roi:true,
  });
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  await login(page,s.keys.reviewer);
  await page.goto(s.base+"/app/#/jobs/"+id+"/reviews");
  await page.getByRole("button",{name:"sign_date",exact:true}).click();
  const panel=page.locator(".review-panel");
  await panel.getByRole("button",{name:"Load evidence"}).click();
  const checks=panel.locator(".signing-checks button");
  await expect(checks).toHaveCount(2);
  await page.getByRole("button",{name:"中文"}).click();
  await checks.nth(1).click();
  const selected=panel.locator('.hits li[data-current=true]');
  await expect(selected.locator(".date-band")).toContainText("2028-12-23");
  await expect.poll(()=>selected.evaluate(el=>Math.abs(el.getBoundingClientRect().top-el.parentElement!.getBoundingClientRect().top))).toBeLessThan(12);
  await checks.first().evaluate(el=>el.scrollIntoView({block:"center"}));
  await page.screenshot({path:info.outputPath("checked-date-zh.png")});
  await selected.getByRole("button",{name:"填入更正值"}).click();
  await expect(panel.locator('input[id^="rv-value-"]')).toHaveValue("2028-12-23");
  const save=page.waitForResponse(r=>r.url().endsWith("/decisions"));
  await panel.getByRole("button",{name:"更正",exact:true}).click();
  expect((await (await save).json()).status).toBe("resolved");
});

test("confirm identical signatory dates without inheriting a previous agreement",async({page},info)=>{
  const s=state(),file=info.outputPath("signing-review.pdf");
  execFileSync("../.venv/bin/python",["-c",`
from reportlab.pdfgen.canvas import Canvas
from omniocr.data_factory.synth import draw_text
from sys import argv
pdf=Canvas(argv[1],pagesize=(653,410),invariant=1)
pdf.setFillColorRGB(.03,.21,.22)
draw_text(pdf,38,360,"服务协议   /   签署信息",20)
pdf.line(38,340,610,340)
draw_text(pdf,38,300,"合同编号：DEMO-SG-036",14)
draw_text(pdf,38,254,"原销售合同签署日期：2028年9月13日",14)
draw_text(pdf,38,210,"双方以最后一方签字盖章之日为签约日。",14)
draw_text(pdf,38,158,"签约时间（甲方）：2036年2月29日，乙方（盖章）签署日期：2036年2月29日",15)
draw_text(pdf,38,40,"演示样张   /   同日签署与历史日期核对",11)
pdf.showPage()
pdf.save()
`,file]);
  const id=await uploadJob(s.keys.operator,file,{
    schema:{template:"purchase_contract"},native_text:"auto",engines:["E09"],languages:"chi_sim",repair:"off"
  });
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  await login(page,s.keys.reviewer);
  await page.goto(s.base+"/app/#/jobs/"+id+"/reviews");
  await page.getByRole("button",{name:"sign_date",exact:true}).click();
  const panel=page.locator(".review-panel");
  await panel.getByRole("button",{name:"Load evidence"}).click();
  const links=panel.getByRole("navigation",{name:"Check signing sources"});
  await expect(links.locator("button")).toHaveCount(2);
  await expect(links.locator(".signatory-tag")).toHaveCount(2);
  await expect(links).not.toContainText("2028");
  await expect(panel.getByRole("button",{name:"Accept",exact:true})).toBeDisabled();
  const highlight=panel.locator(".signing-line mark");
  await links.locator("button").first().click();
  await expect(highlight).toHaveText("2036年2月29日");
  const start=await highlight.evaluate(el=>el.previousSibling?.textContent?.length);
  await links.locator("button").last().click();
  await expect(highlight).toHaveText("2036年2月29日");
  const end=await highlight.evaluate(el=>el.previousSibling?.textContent?.length);
  expect(end).toBeGreaterThan(start!);
  await expect(panel.getByLabel("Corrected value")).toHaveValue("");
  await page.getByRole("button",{name:"中文"}).click();
  await panel.getByRole("navigation",{name:"核对签署来源"}).evaluate(el=>el.scrollIntoView({block:"center"}));
  await page.screenshot({path:info.outputPath("signing-review.png")});
  await panel.locator('input[id^="rv-value-"]').fill("2036-02-29");
  const saved=page.waitForResponse(r=>r.url().endsWith("/decisions") && r.request().method()==="POST");
  await panel.getByRole("button",{name:"更正",exact:true}).click();
  expect((await saved).status()).toBe(201);
});
