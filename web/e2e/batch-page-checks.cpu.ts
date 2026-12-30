import {execFileSync} from "node:child_process";
import {expect,test} from "@playwright/test";
import {api,login,state,uploadJob,waitJob} from "./helpers";

test("batch filters open matching original pages of a mixed PDF",async({page},info)=>{
  const s=state(), file=info.outputPath("inspection.pdf");
  execFileSync("../.venv/bin/python",["-c",`
from reportlab.pdfgen.canvas import Canvas
from reportlab.lib.utils import ImageReader
from PIL import Image,ImageDraw,ImageFont
from sys import argv
pdf=Canvas(argv[1],pagesize=(500,390),invariant=1)
sheet=Image.new("RGB",(1000,780),"white")
draw=ImageDraw.Draw(sheet)
font=ImageFont.truetype("DejaVuSans.ttf",40)
for i,line in enumerate(["DELIVERY REPORT","North Dock","Scanned copy"]):
    draw.text((90,90+i*90),line,font=font,fill="black")
pdf.drawImage(ImageReader(sheet),0,0,500,390)
pdf.showPage()
for number in [2,3]:
    pdf.setFillColorRGB(.02,.26,.28)
    pdf.setFont("Helvetica-Bold",20)
    pdf.drawString(48,326,"DELIVERY REPORT")
    pdf.line(48,308,450,308)
    pdf.setFont("Helvetica",16)
    pdf.drawString(48,252,"Inspection record for loading gate "+str(number))
    pdf.drawString(48,215,"Total units received   "+str(100+number))
    pdf.drawString(48,52,"Original record    /    Sheet 0"+str(number))
    pdf.showPage()
pdf.save()
`,file]);
  const key=s.keys.operator;
  const id=await uploadJob(key,file,{native_text:"verify",engines:["E09"],languages:"eng",dpi:180,repair:"off"},"coverage-batch-e2e");
  expect(await waitJob(key,id)).toBe("succeeded");
  const {batch_id}=await api<{batch_id:string}>(key,"GET","/api/v1/jobs/"+id);
  await login(page,s.keys.reviewer);
  await page.goto(s.base+"/app/#/jobs/batch/"+batch_id);
  const two=page.locator(".check-filters [data-check=multiple_lineages]");
  await expect(two.locator("b")).toHaveText("2");
  await expect(page.locator(".check-filters [data-check=read_gaps] b")).toHaveText("0");
  await two.click();
  await expect(page.locator(".check-strip")).toContainText("2 / 3");
  await page.locator(".check-strip").click();
  const banner=page.locator(".batch-check-focus"), rows=page.locator(".agent-pages > div");
  await expect(rows).toHaveCount(2);
  await expect(page.locator('img[alt="Page 2"]')).toBeVisible();
  await banner.getByRole("button",{name:/Next match/}).click();
  await expect(page.locator('img[alt="Page 3"]')).toBeVisible();
  await page.getByRole("button",{name:"中文"}).click();
  await banner.evaluate(el=>el.scrollIntoView({block:"center"}));
  await page.screenshot({path:info.outputPath("matches.png")});
  await banner.getByRole("link").click();
  await expect(two).toHaveAttribute("aria-pressed","true");
});

test("an empty filtered batch never opens unrelated documents after a change in coverage",async({page},info)=>{
  const s=state(),key=s.keys.operator;
  let id="";
  for(const [i,mode] of (["verify","auto"] as const).entries()){
    const path=info.outputPath("receiving-"+i+".pdf");
    execFileSync("../.venv/bin/python",["-c",`
from reportlab.pdfgen.canvas import Canvas
from sys import argv
c=Canvas(argv[1],pagesize=(480,315),invariant=1)
c.setFont("Helvetica",16)
c.drawString(40,240,"Warehouse receiving record   "+argv[2])
c.drawString(40,180,"Document number   RX-407"+argv[2])
c.drawString(40,135,"North coast warehouse")
c.showPage()
c.save()
`,path,String(i)]);
    id=await uploadJob(key,path,{native_text:mode,engines:["E09"],languages:"eng",repair:"off"},"checks-empty-batch");
    expect(await waitJob(key,id)).toBe("succeeded");
  }
  const {batch_id}=await api<{batch_id:string}>(key,"GET","/api/v1/jobs/"+id);
  await login(page,s.keys.reviewer);
  await page.goto(s.base+"/app/#/jobs/batch/"+batch_id+"/checks/read_gaps");
  const summary=page.locator(".batch-steps");
  await expect(summary.locator('[role="status"]')).toContainText("No pages match");
  await expect(summary.locator(".check-strip")).toHaveCount(0);
  await summary.locator('button[data-check=all]').click();
  await expect(summary.locator(".check-strip")).toHaveCount(2);
  await summary.locator('button[data-check=single_lineage]').click();
  await expect(summary.locator("tbody tr")).toHaveCount(1);
  await expect(summary.locator("tbody tr")).toContainText("receiving-1.pdf");
  await summary.locator(".check-strip").click();
  await expect(page.locator(".batch-check-focus")).toContainText("Single source");
  await expect(page.locator('.agent-pages [data-current=true]')).toHaveCount(1);
});
