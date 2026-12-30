import {execFileSync} from "node:child_process";
import {expect,test} from "@playwright/test";
import {api,login,state,uploadJob,waitJob} from "./helpers";
import type {JobResult} from "../src/api/types";

test("inspect raw OCR words on the original even when native text is preferred",async({page},info)=>{
  const s=state(), key=s.keys.operator, file=info.outputPath("approval.pdf");
  execFileSync("../.venv/bin/python",["-c",`
from reportlab.pdfgen.canvas import Canvas
from sys import argv
pdf=Canvas(argv[1],pagesize=(508,360),invariant=1)
pdf.setFillColorRGB(.01,.24,.23)
pdf.setFont("Helvetica-Bold",19)
pdf.drawString(38,302,"ACCEPTANCE REPORT")
pdf.line(38,283,460,283)
pdf.setFont("Helvetica",17)
pdf.drawString(38,225,"Package number: 8364")
pdf.drawString(38,182,"Destination: Mountain View")
pdf.drawString(38,116,"Approved for delivery")
pdf.showPage()
pdf.save()
`,file]);
  const id=await uploadJob(key,file,{engines:["E09"],languages:"eng",native_text:"verify",dpi:200,repair:"off"});
  expect(await waitJob(key,id)).toBe("succeeded");
  const result=await api<JobResult>(key,"GET","/api/v1/jobs/"+id+"/result");
  const pool=result.document.candidates!;
  const source=pool.find(c=>c.engine_id==="E09" && c.text==="Package number: 8364")!;
  expect(source).toBeDefined();
  const word=pool.find(c=>c.parent_candidate_id===source.candidate_id && c.text==="8364")!;
  expect(word.polygon).not.toEqual(source.polygon);
  expect(word.native_scores?.[0]?.name).toBe("tesseract_word_conf");
  await login(page,s.keys.reviewer);
  await page.goto(s.base+"/app/#/jobs/"+id+"/timeline/reconcile/1");
  const rows=page.locator(".process-stages .line-readings");
  await rows.getByRole("searchbox").fill("Package");
  const detail=rows.locator(".word-boxes");
  await detail.locator("summary").click();
  const digits=detail.locator("button").filter({hasText:"8364"});
  await expect(digits).toContainText("Raw "+word.native_scores![0]!.value);
  await digits.click();
  const lens=page.locator(".evidence-lens");
  await expect(lens.locator("code")).toHaveText("8364");
  await expect(lens.locator("canvas")).toBeVisible();
  await expect(digits).toHaveAttribute("aria-pressed","true");
  await page.getByRole("button",{name:"中文"}).click();
  await detail.evaluate(el=>el.scrollIntoView({block:"center"}));
  await page.screenshot({path:info.outputPath("words.png"),animations:"disabled"});
  await detail.locator("button").filter({hasText:"Package"}).click();
  await expect(lens.locator("code")).toHaveText("Package");
  await expect(digits).toHaveAttribute("aria-pressed","false");
});
