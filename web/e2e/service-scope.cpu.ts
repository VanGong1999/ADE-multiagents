import {execFileSync} from "node:child_process";
import {expect,test} from "@playwright/test";
import {login,state,uploadJob,waitJob} from "./helpers";

test("review the written service total with the separate net line", async({page},info)=>{
  const s=state(),file=info.outputPath("fee.pdf");
  execFileSync("../.venv/bin/python",["-c",`
from reportlab.pdfgen.canvas import Canvas
from omniocr.data_factory.synth import draw_text
from sys import argv
pdf=Canvas(argv[1],pagesize=(590,418),invariant=1)
pdf.setFillColorRGB(.03,.21,.22)
draw_text(pdf,40,367,"设备维护合同  /  价格条款",20)
pdf.line(40,347,550,347)
draw_text(pdf,40,305,"合同编号：DEMO-201",14)
draw_text(pdf,40,244,"3.2 含税合同价格（维护服务费用）为人民币（大写）叁万壹仟捌佰元整",14)
draw_text(pdf,40,211,"3.3 不含税合同价格为人民币 30,000.00 元",14)
draw_text(pdf,40,178,"3.4 税额为人民币 1,800.00 元",14)
draw_text(pdf,40,42,"演示样张  /  请核对含税服务费用",11)
pdf.showPage()
pdf.save()
`,file]);
  const id=await uploadJob(s.keys.operator,file,{schema:{template:"purchase_contract"},native_text:"auto",
    engines:["E09"],languages:"chi_sim",repair:"off"});
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  await login(page,s.keys.reviewer);
  await page.goto(s.base+"/app/#/jobs/"+id+"/reviews");
  await page.getByRole("button",{name:"amount",exact:true}).click();
  const panel=page.locator(".review-panel");
  await panel.getByRole("button",{name:"Load evidence"}).click();
  await expect(panel).toContainText("Only the written service total");
  await expect(panel).toContainText("30,000.00");
  await expect(panel.getByRole("button",{name:"Accept",exact:true})).toBeDisabled();
  await expect(panel.getByLabel("Corrected value")).toHaveValue("");
  await page.getByRole("button",{name:"中文"}).click();
  await expect(panel).toContainText("含税服务费用只见大写");
  await panel.evaluate(el=>el.scrollIntoView({block:"start"}));
  await page.screenshot({path:info.outputPath("service.png")});
});
