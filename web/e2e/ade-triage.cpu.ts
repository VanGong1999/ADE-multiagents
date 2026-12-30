import {execFileSync} from "node:child_process";
import {expect,test} from "@playwright/test";
import {login,state,uploadJob,waitJob} from "./helpers";

test("filter ADE handoffs to the pages with regional OCR, then restore source order",async({page},info)=>{
  test.skip(!process.env.OMNIOCR_E2E_PPV5,"Requires local PP-OCRv5 models");
  const s=state(),file=info.outputPath("triage.pdf");
  execFileSync("../.venv/bin/python",["-c",`
from reportlab.pdfgen.canvas import Canvas
from omniocr.data_factory.synth import draw_text
from sys import argv
pdf=Canvas(argv[1],pagesize=(462,432),invariant=1)
for i,line in enumerate(["交付目录与验收规范","签署日期：2028年10月23日","签署日期：2028年10月26日"]):
    pdf.setFillColorRGB(.03,.21,.22)
    draw_text(pdf,35,383,"采购合同  /  材料 0"+str(i+1),18)
    pdf.line(35,365,422,365)
    draw_text(pdf,35,285,line,18)
    draw_text(pdf,35,33,"样张  /  原始凭据核查",11)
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
  const filters=page.locator(".ade-filters");
  const regional=filters.locator("button[data-kind=regional]");
  const rows=page.locator(".agent-pages > div");
  await expect(rows).toHaveCount(3);
  await expect(regional).toContainText("Regional OCR");
  await regional.click();
  await expect(rows).toHaveCount(2);
  await expect(rows.first().locator(".ade-origins")).toContainText("Tesseract");
  await expect(rows.last().locator(".ade-origins")).toContainText("PP-OCRv5 Mobile");
  await page.getByRole("button",{name:"中文"}).click();
  await expect(filters).toContainText("显示 2 / 3 页");
  await expect(rows.first().locator("button.link").first()).toContainText("2");
  await expect(rows.last().locator("button.link").first()).toContainText("3");
  await filters.evaluate(el=>el.scrollIntoView({block:"center"}));
  await page.screenshot({path:info.outputPath("triage-zh.png")});
  await regional.click();
  await expect(rows).toHaveCount(3);
  await expect(rows.first().locator("button.link").first()).toContainText("1");
});
