import {execFileSync} from "node:child_process";
import {expect,test} from "@playwright/test";
import {login,state,uploadJob,waitJob} from "./helpers";

test("review repeated references by physical page and jump to the competing citation",async ({page},info)=>{
  const s=state(), file=info.outputPath("reference-pages.pdf");
  execFileSync("../.venv/bin/python",["-c",`
from reportlab.pdfgen.canvas import Canvas
from sys import argv
pdf=Canvas(argv[1],pagesize=(480,430),invariant=1)
for i,code in enumerate(("ADE-7208","ADE-7208","ADE-7203"),1):
 pdf.setFont("Helvetica-Bold",16)
 pdf.drawString(40,365,"Delivery schedule")
 pdf.setFont("Helvetica",12)
 pdf.drawString(40,318,"Contract No: "+code)
 pdf.drawString(40,286,"Date: 2025-06-07")
 pdf.drawString(40,254,"Delivery site: Distribution Center "+str(i))
 pdf.drawString(40,222,"This page is a reference for delivery planning.")
 pdf.drawString(40,48,"Schedule "+str(i))
 pdf.showPage()
pdf.save()
`,file]);
  const id=await uploadJob(s.keys.operator,file,{
    schema:{template:"purchase_contract"}, native_text:"auto", engines:["E09"],languages:"eng",repair:"off"
  });
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  await login(page,s.keys.reviewer);
  await page.goto(s.base+"/app/#/jobs/"+id);
  await page.locator(".field-name").filter({hasText:"contract_no"}).click();
  const lines=page.locator(".source-lines");
  await expect(lines.locator(".source-totals")).toContainText("Locations 3");
  await expect(lines.locator(".field-diff")).toHaveText(["8","3"]);
  await lines.getByRole("button",{name:/Locate ADE-7208, page 2/}).click();
  await expect(page.locator(".wb-canvas img").first()).toHaveAttribute("alt","Page 2");
  await expect(lines.locator(".occurrence-links [aria-current]")).toContainText("Page 2");
  await lines.locator(".source-reading").last().getByRole("button").click();
  await expect(page.locator(".wb-canvas img").first()).toHaveAttribute("alt","Page 3");
  await page.getByRole("button",{name:"中文"}).click();
  await expect(lines.locator(".source-totals")).toContainText("2 种原文");
  await expect(lines.locator('[aria-current="location"]')).toContainText("7203");
  await lines.evaluate(el=>el.scrollIntoView({block:"center"}));
  await page.screenshot({path:info.outputPath("references-zh.png")});
  await page.locator(".field-name").filter({hasText:"sign_date"}).click();
  await expect(lines.locator(".occurrence-links button")).toHaveCount(3);
  await expect(lines.locator(".field-diff")).toHaveCount(0);
});
