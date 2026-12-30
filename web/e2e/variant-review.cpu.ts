import {execFileSync} from "node:child_process";
import {expect,test} from "@playwright/test";
import {login,state,uploadJob,waitJob} from "./helpers";

test("review a mixed capital spelling and a missing date separator on the same PDF",async({page},info)=>{
  const s=state(),file=info.outputPath("declaration.pdf");
  execFileSync("../.venv/bin/python",["-c",`
from reportlab.pdfgen.canvas import Canvas
from omniocr.data_factory.synth import draw_text
from sys import argv
pdf=Canvas(argv[1],pagesize=(560,395),invariant=1)
pdf.setFillColorRGB(.03,.21,.22)
draw_text(pdf,40,345,"技术服务合同  /  费用与签署",20)
pdf.line(40,323,515,323)
draw_text(pdf,40,287,"合同编号：DEMO-109",14)
draw_text(pdf,40,224,"4.8 本合同价格为人民币（大写）叁万五仟陆佰",15)
draw_text(pdf,40,200,"元整（￥35,600.00元）（含税）",15)
draw_text(pdf,40,138,"签署日期：203211.23",15)
draw_text(pdf,40,34,"演示样张  /  请核对大写金额与签署日期",11)
pdf.showPage()
pdf.save()
`,file]);
  const id=await uploadJob(s.keys.operator,file,{
    schema:{template:"purchase_contract"},native_text:"auto",engines:["E09"],languages:"chi_sim",repair:"off"
  });
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  await login(page,s.keys.reviewer);
  await page.goto(s.base+"/app/#/jobs/"+id+"/reviews");
  const panel=page.locator(".review-panel");
  for(const field of ["sign_date","amount"]){
    await page.getByRole("button",{name:field,exact:true}).click();
    await panel.getByRole("button",{name:"Load evidence"}).click();
    if(field==="sign_date"){
      await expect(panel.locator(".receipt-stop")).toContainText("date separator");
    }else{
      await expect(panel.locator('[data-result="variant"] mark.written-variant')).toHaveText("五");
    }
    await expect(panel.getByRole("button",{name:"Accept",exact:true})).toBeDisabled();
    await expect(panel.getByLabel("Corrected value")).toBeEditable();
  }
  await page.getByRole("button",{name:"中文"}).click();
  const card=panel.locator('[data-result="variant"]');
  await expect(card).toContainText("换算相符，需核字");
  await card.evaluate(el=>el.scrollIntoView({block:"center"}));
  await page.screenshot({path:info.outputPath("variant-zh.png")});
});
