import {execFileSync} from "node:child_process";
import {expect,test} from "@playwright/test";
import {login,state,uploadJob,waitJob} from "./helpers";

test("follow the printed tax label from field to the review receipt",async({page},info)=>{
  const s=state(),file=info.outputPath("tax-label.pdf");
  execFileSync("../.venv/bin/python",["-c",`
from reportlab.pdfgen.canvas import Canvas
from omniocr.data_factory.synth import draw_text
from sys import argv
pdf=Canvas(argv[1],pagesize=(565,456),invariant=1)
pdf.setFillColorRGB(.02,.2,.23)
draw_text(pdf,38,405,"采购合同  /  费用组成",20)
pdf.line(38,385,516,385)
draw_text(pdf,38,312,"2.7 本合同价格为人民币（大写）壹万贰仟叁佰肆拾伍元整",16)
draw_text(pdf,38,289,"（￥12,345.00元）",16)
draw_text(pdf,38,266,"（含税），其中不含税价为12000元，税额为345元。",16)
draw_text(pdf,38,55,"演示件  /  金额与含税依据",12)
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
  const marker=page.locator(".field-amount .tax-marker");
  await expect(marker).toContainText("Tax-inclusive label");
  await marker.click();
  await expect(marker).toHaveAttribute("aria-pressed","true");
  await page.getByRole("button",{name:/Open field review.*amount/}).click();
  const panel=page.locator(".review-panel");
  const evidence=page.waitForResponse(r=>r.url().endsWith("/evidence/query"));
  await panel.getByRole("button",{name:"Load evidence"}).click();
  const receipt=(await (await evidence).json()).cny_check;
  expect(receipt.status).toBe("match");
  expect(receipt.computed).toBe("12345.00");
  expect(new Set([receipt.tax_marker.atom,receipt.words_atom,receipt.digits_atom]).size).toBe(3);
  await page.getByRole("button",{name:"中文"}).click();
  const label=panel.locator(".tax-marker");
  await label.click();
  await expect(label).toHaveAttribute("aria-pressed","true");
  await expect(panel.locator('li[data-current="true"]')).toContainText("含税");
  await label.evaluate(el=>el.scrollIntoView({block:"center"}));
  await page.screenshot({path:info.outputPath("tax-label-zh.png")});
});
