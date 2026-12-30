import {execFileSync} from "node:child_process";
import {expect,test} from "@playwright/test";
import {login,state,uploadJob,waitJob} from "./helpers";

test("field counts lead to the selected contract evidence across pages",async({page},info)=>{
  const s=state(),file=info.outputPath("contract-coverage.pdf");
  execFileSync("../.venv/bin/python",["-c",`
from reportlab.pdfgen.canvas import Canvas
from omniocr.data_factory.synth import draw_text
from sys import argv
pdf=Canvas(argv[1],pagesize=(540,420),invariant=1)
for i,terms in enumerate([
 ["合同编号：DEMO-99121","签署日期：2026年11月15日","签署日期：2026年11月16日"],
 ["合同总价：12,O00.00元","请核对总价中的数字和字母。"]
]):
 pdf.setFillColorRGB(.03,.21,.22)
 draw_text(pdf,40,370,"采购合同  /  "+("签署信息" if not i else "费用条款"),20)
 pdf.line(40,350,500,350)
 for index,line in enumerate(terms):
  draw_text(pdf,40,296-index*46,line,15)
 draw_text(pdf,40,40,"演示样张  /  ADE 字段核对",11)
 pdf.showPage()
pdf.save()
`,file]);
  const id=await uploadJob(s.keys.operator,file,{
    schema:{template:"purchase_contract"},native_text:"auto",engines:["E09"],languages:"chi_sim",repair:"off"
  });
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  await login(page,s.keys.operator);
  await page.goto(s.base+"/app/#/jobs/"+id+"/timeline");
  const report=page.locator(".contract-coverage");
  await expect(report.locator("tr[data-path=contract_no]")).toHaveAttribute("data-outcome","review");
  await expect(report.locator("tr[data-path=sign_date] td")).toHaveText(["2","2","2","Conflict"]);
  await expect(report.locator("tr[data-path=amount] td")).toHaveText(["1","1","0","Unparsed"]);
  await page.getByRole("button",{name:"中文"}).click();
  await report.evaluate(el=>el.scrollIntoView({block:"center"}));
  await page.screenshot({path:info.outputPath("coverage.png")});
  await report.getByRole("button",{name:"查看总价及原文"}).click();
  await expect(page.locator('tr[aria-selected="true"] .field-name')).toContainText("amount");
  await expect(page.locator(".wb-canvas img")).toHaveAttribute("alt",/2/);
  await expect(page.locator(".field-review-link")).toContainText("amount");
});
