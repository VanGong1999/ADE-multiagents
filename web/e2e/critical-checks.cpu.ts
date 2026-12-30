import {execFileSync} from "node:child_process";
import {expect,test} from "@playwright/test";
import {login,state,uploadJob,waitJob} from "./helpers";

test("inspect a critical total from the ADE timeline and open its source",async({page},info)=>{
  const s=state(),file=info.outputPath("checks.pdf");
  execFileSync("../.venv/bin/python",["-c",`
from reportlab.pdfgen.canvas import Canvas
from omniocr.data_factory.synth import draw_text
from sys import argv
pdf=Canvas(argv[1],pagesize=(625,445),invariant=1)
pdf.setFillColorRGB(.02,.2,.23)
draw_text(pdf,35,389,"采购合同   /   交付及结算",21)
pdf.line(35,370,585,370)
draw_text(pdf,35,320,"合同编号：EX-2028-041",16)
draw_text(pdf,35,265,"2.3 本合同价格为人民币（大写）肆万伍仟陆佰元整",16)
draw_text(pdf,35,242,"（￥45,600.00元）（含税）",16)
draw_text(pdf,35,163,"签订日期：2028年7月19日",16)
draw_text(pdf,35,44,"演示样张  /  关键字段审核",11)
pdf.showPage()
pdf.save()
`,file]);
  const id=await uploadJob(s.keys.operator,file,{
    schema:{template:"purchase_contract"},native_text:"auto",engines:["E09"],languages:"chi_sim",repair:"off"
  });
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  await login(page,s.keys.reviewer);
  await page.goto(s.base+"/app/#/jobs/"+id+"/timeline");
  const card=page.getByRole("region",{name:"Critical fields"});
  await expect(card.locator("button[title=amount]")).toContainText("45600");
  await card.locator("header button").click();
  await expect(card.locator("header button")).toHaveAttribute("aria-pressed","true");
  await page.getByRole("button",{name:"中文"}).click();
  const total=page.locator(".critical-checks button[title=amount]");
  await total.evaluate(el=>el.scrollIntoView({block:"center"}));
  await page.screenshot({path:info.outputPath("checks-zh.png")});
  await total.click();
  await expect(page.locator('tr[aria-selected=true] .field-name .mono')).toHaveText("amount");
  await expect(page.locator(".field-amount")).toContainText("肆万伍仟陆佰元整");
});
