import {execFileSync} from "node:child_process";
import {expect,test,type Page,type TestInfo} from "@playwright/test";
import {login,state,uploadJob,waitJob} from "./helpers";

async function openDocument(page:Page,info:TestInfo,mismatch:boolean){
  page.setDefaultTimeout(10000);
  const s=state(),file=info.outputPath("printed.pdf");
  execFileSync("../.venv/bin/python",["-c",`
from reportlab.pdfgen.canvas import Canvas
from omniocr.data_factory.synth import draw_text
from sys import argv
pdf=Canvas(argv[1],pagesize=(560,490),invariant=1)
pdf.setFillColorRGB(.05,.21,.22)
draw_text(pdf,45,422,"采购合同  /  技术服务",19)
pdf.line(45,397,513,397)
draw_text(pdf,45,364,"合同编号：DEMO-083",12)
draw_text(pdf,45,302,"合同费用总额为人民币_2,420.00元（含税），其中，不含税价格为2200元，税额为${mismatch?"22":"220"}元。",10)
draw_text(pdf,45,175,"5.1 付款方式及交付日期按照附件约定执行。",13)
draw_text(pdf,45,38,"公开样例   /   金额核对",11)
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
  return id;
}

for(const mismatch of [true,false]){
  test("printed gross and net equation with "+(mismatch?"a conflicting":"a matching")+" tax amount",async({page},info)=>{
    await openDocument(page,info,mismatch);
    await page.getByRole("button",{name:/Open field review.*amount/}).click();
    const panel=page.locator(".review-panel");
    await panel.getByRole("button",{name:"Load evidence"}).click();
    const equation=panel.locator(".printed-tax");
    await expect(equation).toHaveAttribute("data-result",mismatch?"mismatch":"match");
    await expect(equation).toContainText("2,420.00元");
    await expect(equation).toContainText(mismatch?"2200 + 22 = 2222.00":"2200 + 220 = 2420.00");
    if(mismatch) await expect(panel.getByRole("button",{name:"Accept",exact:true})).toBeDisabled();
    await page.getByRole("button",{name:"中文"}).click();
    await expect(equation).toContainText(mismatch?"合计与含税小写金额不符":"合计与含税小写金额一致");
    await equation.evaluate(el=>el.scrollIntoView({block:"center"}));
    await page.screenshot({path:info.outputPath(mismatch?"disputed-zh.png":"balanced-zh.png")});
  });
}
