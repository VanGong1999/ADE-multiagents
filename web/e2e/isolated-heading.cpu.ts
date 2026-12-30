import {execFileSync} from "node:child_process";
import {expect,test} from "@playwright/test";
import {login,state,uploadJob,waitJob} from "./helpers";

test("inspect signing fragments across pages and return from the scoped review",async({page},info)=>{
  const s=state(),file=info.outputPath("signing-heading.pdf");
  execFileSync("../.venv/bin/python",["-c",`
from reportlab.pdfgen.canvas import Canvas
from omniocr.data_factory.synth import draw_text
from sys import argv
pdf=Canvas(argv[1],pagesize=(570,452),invariant=1)
for label,lines in [
 ("签署信息",["合同编号：京A-5","签订日期：203-4-","合同总价：61800.00元"]),
 ("交付事项",["验收资料随货提供。"]),
 ("双方签章",["签订日期：203-4-6","签订日期：203-4-6"])
]:
 pdf.setFillColorRGB(.03,.21,.22)
 draw_text(pdf,40,398,"采购合同   /   "+label,19)
 pdf.line(40,376,530,376)
 for i,line in enumerate(lines):
  draw_text(pdf,40,307-i*68,line,16)
 draw_text(pdf,40,34,"演示样张   /   日期缺位",11)
 pdf.showPage()
pdf.save()
`,file]);
  const id=await uploadJob(s.keys.operator,file,{
    schema:{template:"purchase_contract"},native_text:"auto",engines:["E09"],languages:"chi_sim",repair:"off"
  });
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  await login(page,s.keys.reviewer);
  await page.goto(s.base+"/app/#/jobs/"+id+"/timeline");
  await expect(page.getByRole("region",{name:"Contract ID needs review"})).toContainText("京A-5");
  const en=page.getByRole("region",{name:"Signing date needs review"});
  await expect(en).toContainText("Check the standalone date first");
  await expect(en.locator(".source-reading")).toHaveCount(2);
  await expect(en.locator(".identity-role")).toHaveText("Check first");
  await page.getByRole("button",{name:"中文"}).click();
  const card=page.getByRole("region",{name:"签署日期待复核"});
  for(const button of await card.locator(".occurrence-links button").all()){
    await button.click();
    await expect(button).toHaveAttribute("aria-current","location");
    await expect(page.locator(".wb-canvas img")).toHaveAttribute("alt",/3/);
  }
  await card.locator(".source-reading > button").first().click();
  await expect(page.locator(".wb-canvas img")).toHaveAttribute("alt",/1/);
  await expect(page.locator(".evidence-lens")).toBeVisible();
  await card.evaluate(el=>el.scrollIntoView({block:"center"}));
  await page.screenshot({path:info.outputPath("heading.png")});
  await card.getByRole("button",{name:/审核签署日期/}).click();
  await expect(page.locator(".review-panel")).toHaveAttribute("aria-label","field:sign_date");
  await page.getByRole("button",{name:"返回 ADE 流程"}).click();
  await expect(card).toContainText("标准值为空");
});
