import {execFileSync} from "node:child_process";
import {expect,test} from "@playwright/test";
import {login,state,uploadJob,waitJob} from "./helpers";

for(const mismatch of [false,true]) test("located gross fragments · "+(mismatch?"conflict":"agreement"),async({page},info)=>{
  const s=state(),file=info.outputPath("two-rows.pdf");
  execFileSync("../.venv/bin/python",["-c",`
from reportlab.pdfgen.canvas import Canvas
from omniocr.data_factory.synth import draw_text
from sys import argv
pdf=Canvas(argv[1],pagesize=(545,420),invariant=1)
pdf.setFillColorRGB(.03,.21,.22)
draw_text(pdf,40,370,"采购合同  /  付款条款",20)
pdf.line(40,350,505,350)
draw_text(pdf,40,302,"合同总价：12,O00.00元",14)
draw_text(pdf,40,248,"3.2 本合同价格为人民币（大写）贰万贰仟叁佰壹拾元整（￥22，3",14)
draw_text(pdf,40,222,"${mismatch?"19":"10"}）（含税），其中，不含税人民币贰万元",14)
draw_text(pdf,40,46,"演示样张  /  核对跨行金额",11)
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
  await panel.getByRole("button",{name:"Load evidence"}).click();
  const section=panel.locator(".split-check");
  await expect(section).toHaveAttribute("data-result",mismatch?"mismatch":"match");
  await expect(panel.locator(".hits mark.fragment")).toHaveText(["￥22，3",mismatch?"19":"10"]);
  await expect(panel.locator(".hits mark.figure")).toHaveCount(0);
  await expect(section).toContainText("22310.00");
  await expect(section.locator(".split-sources")).toContainText("PDF text");
  await expect(panel).toContainText("12,O00.00");
  await expect(panel.getByRole("button",{name:"Accept",exact:true})).toBeDisabled();
  await expect(panel.locator(".join-amount")).toHaveCount(0);
  await page.getByRole("button",{name:"中文"}).click();
  await section.getByRole("button",{name:/小写续行/}).click();
  await expect(panel.locator("li[data-current=true]")).toContainText("其中，不含税人民币贰万元");
  await section.getByRole("button",{name:/小写首段/}).click();
  await expect(panel.locator("li[data-current=true]")).toContainText("本合同价格为人民币");
  await expect(panel.getByLabel("更正值",{exact:false})).toHaveValue("");
  await section.evaluate(el=>el.scrollIntoView({block:"center"}));
  await page.screenshot({path:info.outputPath("two-rows.png")});
});
