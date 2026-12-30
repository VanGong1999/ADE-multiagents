import {execFileSync} from "node:child_process";
import {expect,test} from "@playwright/test";
import {login,state,uploadJob,waitJob} from "./helpers";

test("review an amount spanning two native lines without drafting a suffix",async({page},info)=>{
  const s=state(),file=info.outputPath("lines.pdf");
  execFileSync("../.venv/bin/python",["-c",`
from reportlab.pdfgen.canvas import Canvas
from omniocr.data_factory.synth import draw_text
from sys import argv
pdf=Canvas(argv[1],pagesize=(560,490),invariant=1)
pdf.setFillColorRGB(.05,.21,.22)
draw_text(pdf,45,422,"原文核对  /  跨行金额演示",19)
pdf.line(45,397,513,397)
draw_text(pdf,45,349,"2.1.3 本合同价格为人民币（大写）壹拾贰万叁仟肆佰伍拾陆元整（￥123，4",12)
draw_text(pdf,45,315,"56.00）（含税），其中，不含税人民币壹拾万",12)
draw_text(pdf,45,38,"示例   /   核对原件上的两行数字",11)
pdf.showPage()
pdf.save()
`,file]);
  const id=await uploadJob(s.keys.operator,file,{
    schema:{template:"purchase_contract"},native_text:"auto",engines:["E09"],languages:"chi_sim",repair:"off"
  });
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  await login(page,s.keys.reviewer);
  await page.goto(s.base+"/app/#/jobs/"+id+"/reviews");
  await page.getByRole("button",{name:"amount",exact:true}).click();
  const panel=page.locator(".review-panel");
  const clue=panel.locator(".page-clues button").first();
  await expect(clue).toContainText("Figures across two lines");
  await clue.click();
  const section=panel.locator(".split-check");
  await expect(section).toHaveAttribute("data-result","match");
  await expect(section).toContainText("123456");
  await section.getByRole("button").last().click();
  await section.getByRole("button").first().click();
  await expect(panel.getByLabel("Corrected value")).toHaveValue("");
  await expect(panel.locator(".split-draft")).toHaveCount(0);
  await page.getByRole("button",{name:"中文"}).click();
  await section.evaluate(el=>el.scrollIntoView({block:"center"}));
  await page.screenshot({path:info.outputPath("grouped-zh.png")});
});
