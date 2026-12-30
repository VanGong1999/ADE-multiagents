import {execFileSync} from "node:child_process";
import {expect,test} from "@playwright/test";
import {login,state,uploadJob,waitJob} from "./helpers";

test("trace a held fee across three spans and switch to its review receipt",async({page},info)=>{
  const s=state(),file=info.outputPath("fee-audit.pdf");
  execFileSync("../.venv/bin/python",["-c",`
from reportlab.pdfgen.canvas import Canvas
from omniocr.data_factory.synth import draw_text
from sys import argv
pdf=Canvas(argv[1],pagesize=(625,460),invariant=1)
pdf.setFillColorRGB(.04,.22,.23)
draw_text(pdf,42,412,"费用核对表   /   大小写金额",19)
pdf.line(42,396,580,396)
draw_text(pdf,42,350,"本协议费用总额为人民币12680.00元（含税），（大写：壹万贰仟陆",15)
draw_text(pdf,42,326,"佰玖拾元整），增值税税率见附件。",15)
draw_text(pdf,42,52,"演示数据   /   请核对原始凭据",11)
pdf.showPage()
pdf.save()
`,file]);
  const id=await uploadJob(s.keys.operator,file,{
    schema:{template:"purchase_contract"},native_text:"auto",engines:["E09"],languages:"chi_sim",repair:"off"
  });
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  await login(page,s.keys.reviewer);
  await page.goto(s.base+"/app/#/jobs/"+id+"/timeline");
  const card=page.getByRole("region",{name:"Total needs review"});
  await expect(card).toContainText("Amounts differ");
  for(const [i,text] of ["12680.00元","壹万贰仟陆","佰玖拾元整"].entries()){
    const target=card.locator("li button").nth(i);
    await target.click();
    await expect(target).toHaveAttribute("aria-pressed","true");
    await expect(card.locator("mark")).toHaveText(text);
    await expect(page.locator(".evidence-lens")).toBeVisible();
  }
  await page.getByRole("button",{name:"中文"}).click();
  const view=page.locator(".amount-review-path");
  await view.evaluate(el=>el.scrollIntoView({block:"center"}));
  await page.screenshot({path:info.outputPath("fee.png")});
  await view.getByRole("button",{name:/复核总价/}).click();
  const panel=page.locator(".review-panel");
  await expect(panel).toHaveAttribute("aria-label","field:amount");
  await page.getByRole("button",{name:"English"}).click();
  await panel.getByRole("button",{name:"Load evidence"}).click();
  await panel.locator(".capital-tail").click();
  await expect(panel.locator(".capital-tail")).toHaveAttribute("aria-pressed","true");
  await expect(panel.locator(".paired-line")).toHaveCount(0);
  await expect(panel.getByRole("button",{name:"Accept",exact:true})).toBeDisabled();
});

test("a missing total leads to scoped lookup without showing an invented amount",async({page},info)=>{
  const s=state(),file=info.outputPath("appendix.pdf");
  execFileSync("../.venv/bin/python",["-c",`
from reportlab.pdfgen.canvas import Canvas
from omniocr.data_factory.synth import draw_text
from sys import argv
pdf=Canvas(argv[1],pagesize=(525,430),invariant=1)
draw_text(pdf,36,390,"附件清单   /   采购材料",17)
draw_text(pdf,36,330,"合同编号：DOC-42781",15)
draw_text(pdf,36,280,"费用条款请查阅附件原件。",15)
pdf.showPage()
pdf.save()
`,file]);
  const id=await uploadJob(s.keys.operator,file,{
    schema:{template:"purchase_contract"},native_text:"auto",engines:["E09"],languages:"chi_sim",repair:"off"
  });
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  await login(page,s.keys.reviewer);
  await page.goto(s.base+"/app/#/jobs/"+id+"/timeline");
  const card=page.locator(".amount-review-path");
  await expect(card).toContainText("No source located");
  await expect(card.locator("li")).toHaveCount(0);
  await card.getByRole("button",{name:/Review total/}).click();
  const panel=page.locator(".review-panel");
  await expect(panel).toHaveAttribute("aria-label","field:amount");
  await expect(panel.getByRole("button",{name:"Find source lines"})).toBeEnabled();
  await expect(panel.getByRole("button",{name:"Accept",exact:true})).toHaveCount(0);
  await expect(panel.getByRole("button",{name:"Correct",exact:true})).toBeDisabled();
});
