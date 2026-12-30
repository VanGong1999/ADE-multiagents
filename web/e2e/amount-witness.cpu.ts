import {execFileSync} from "node:child_process";
import {expect,test} from "@playwright/test";
import {login,state,uploadJob,waitJob} from "./helpers";

test("a second printed price with conflicting words leads directly to both source ranges",async ({page},info)=>{
  page.setDefaultTimeout(15000);
  const s=state(), file=info.outputPath("printed-amount.pdf");
  execFileSync("../.venv/bin/python",["-c",`
from reportlab.pdfgen.canvas import Canvas
from omniocr.data_factory.synth import draw_text
from sys import argv
pdf=Canvas(argv[1],pagesize=(520,460),invariant=1)
for n,text in enumerate(("合同总金额：1600.00元","本合同价款为1600元（人民币大写贰仟元整）"),1):
 pdf.setFillColorRGB(.05,.21,.22)
 draw_text(pdf,44,397,"设备采购合同" if n==1 else "附件  设备结算条款",19)
 pdf.setLineWidth(1)
 pdf.line(44,374,472,374)
 draw_text(pdf,44,338,"合同编号：DEMO-805",12)
 draw_text(pdf,44,296,"双方确认设备交付后，依据以下条款办理结算。",13)
 draw_text(pdf,44,252,text,14)
 draw_text(pdf,44,210,"收款账户信息与验收凭证应由专人复核。",13)
 draw_text(pdf,44,42,"示例文件   /   第 "+str(n)+" 页",10)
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
  const card=page.locator(".field-amount");
  await expect(card).toHaveAttribute("data-result","mismatch");
  await expect(page.locator(".wb-canvas img").first()).toHaveAttribute("alt","Page 2");
  const words=card.getByRole("button",{name:/In words/});
  await words.click();
  await expect(words).toHaveAttribute("aria-pressed","true");
  await expect(card.locator("mark")).toHaveText("贰仟元整");
  await page.getByRole("button",{name:"中文"}).click();
  await card.evaluate(el=>el.scrollIntoView({block:"center"}));
  await expect(card).toContainText("金额不一致");
  await page.screenshot({path:info.outputPath("written-zh.png")});
  await card.getByRole("button",{name:/小写原文/}).click();
  await expect(card.locator("mark")).toHaveCount(0);
  await page.locator(".source-reading").filter({hasText:"1600.00元"}).getByRole("button").click();
  await expect(page.locator(".wb-canvas img").first()).toHaveAttribute("alt","第 1 页");
  await expect(card.locator('[aria-pressed="true"]')).toHaveCount(0);
});
