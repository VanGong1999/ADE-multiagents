import {execFileSync} from "node:child_process";
import {expect, test} from "@playwright/test";
import {login, state, uploadJob, waitJob} from "./helpers";

test("inspect the actual mobile signing crop in the review inbox",async({page},info)=>{
  test.skip(!process.env.OMNIOCR_E2E_PPV5,"Local PP-OCRv5 models required");
  const s=state(),file=info.outputPath("date.pdf");
  execFileSync("../.venv/bin/python",["-c",`
from reportlab.pdfgen.canvas import Canvas
from omniocr.data_factory.synth import draw_text
from sys import argv
pdf=Canvas(argv[1],pagesize=(560,520),invariant=1)
pdf.setFillColorRGB(.05,.21,.22)
draw_text(pdf,45,456,"日期核对  /  版面示例",19)
pdf.line(45,430,513,430)
draw_text(pdf,45,352,"签署日期：2026年11月",16)
draw_text(pdf,45,328,"签订日期：2026年10月23日",16)
pdf.showPage()
pdf.save()
`,file]);
  const id=await uploadJob(s.keys.operator,file,{
    schema:{template:"purchase_contract"},native_text:"off",engines:["E10"],
    mode:"audit",languages:"chi_sim",repair:"auto",dpi:200,high_res_roi:true,
  });
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  await login(page,s.keys.reviewer);
  await page.goto(s.base+"/app/#/jobs/"+id+"/reviews");
  await page.getByRole("button",{name:"sign_date",exact:true}).click();
  const panel=page.locator(".review-panel");
  await expect(panel.locator(".page-clues button").or(panel.getByRole("button",{name:"Load evidence"})).first()).toBeVisible();
  const clue=panel.locator(".page-clues button").first();
  if(await clue.isVisible()) await clue.click();
  else await panel.getByRole("button",{name:"Load evidence"}).click();
  const proof=panel.locator(".band-proof").first();
  await proof.getByRole("button",{name:"View 400 DPI input"}).click();
  const img=proof.locator("img");
  await expect.poll(()=>img.evaluate((i:HTMLImageElement)=>i.naturalWidth)).toBeGreaterThan(2600);
  await proof.getByRole("button",{name:"Actual size"}).click();
  await expect(proof.locator(".band-raster")).toHaveAttribute("data-zoom","true");
  await proof.getByRole("button",{name:"Fit width"}).click();
  await page.getByRole("button",{name:"中文"}).click();
  await proof.evaluate(el=>el.scrollIntoView({block:"center"}));
  await page.screenshot({path:info.outputPath("crop-zh.png")});
  await proof.getByRole("button",{name:"收起识别原图"}).click();
  await expect(img).toHaveCount(0);
});

test("navigate from ADE page two to the corresponding aligned engine readings",async({page},info)=>{
  test.skip(!process.env.OMNIOCR_E2E_PPV5,"Local PP-OCRv5 models required");
  const s=state(),file=info.outputPath("lines.pdf");
  execFileSync("../.venv/bin/python",["-c",`
from reportlab.pdfgen.canvas import Canvas
from omniocr.data_factory.synth import draw_text
from sys import argv
pdf=Canvas(argv[1],pagesize=(510,600),invariant=1)
for i in (1,2):
    pdf.setFillColorRGB(.05,.21,.22)
    draw_text(pdf,45,526,"多引擎校对  /  样张 0"+str(i),20)
    pdf.line(45,502,465,502)
    for j in range(5):
        draw_text(pdf,45,442-37*j,"编号  A0"+str(i)+"-00"+str(j)+"        记录日期  2026年12月2"+str(j)+"日",14)
    pdf.showPage()
pdf.save()
`,file]);
  const id=await uploadJob(s.keys.operator,file,{
    native_text:"off",engines:["E10","E09"],mode:"audit",languages:"chi_sim",repair:"off",dpi:200,
  });
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  await login(page,s.keys.operator);
  await page.goto(s.base+"/app/#/jobs/"+id+"/timeline");
  const group=page.locator(".page-compare").nth(1);
  await expect(group).toBeVisible();
  const button=group.locator("button").first();
  const kind=await button.getAttribute("data-kind");
  await page.getByRole("button",{name:"中文"}).click();
  await group.evaluate(el=>el.scrollIntoView({block:"center"}));
  await page.screenshot({path:info.outputPath("compare-zh.png")});
  await button.click();
  const readings=page.locator(".line-readings");
  await expect(readings.locator("select")).toHaveValue("1");
  await expect(readings.locator(".reading-filters button[aria-pressed=true]")).toHaveAttribute("data-kind",kind!);
  await expect(readings.locator("article").first()).toContainText("PP-OCRv5 Mobile");
  await readings.locator("article button:enabled").first().click();
  await expect(readings.locator("article button[data-selected=true]")).toHaveCount(1);
  await readings.evaluate(el=>el.scrollIntoView({block:"start"}));
  await page.screenshot({path:info.outputPath("readings-zh.png")});
});

test("focus the second physical date line at native input scale",async({page},info)=>{
  test.skip(!process.env.OMNIOCR_E2E_PPV5,"Local PP-OCRv5 models required");
  const s=state(),file=info.outputPath("markers.pdf");
  execFileSync("../.venv/bin/python",["-c",`
from reportlab.pdfgen.canvas import Canvas
from omniocr.data_factory.synth import draw_text
from sys import argv
pdf=Canvas(argv[1],pagesize=(540,520),invariant=1)
pdf.setFillColorRGB(.05,.21,.22)
draw_text(pdf,45,456,"原文定位  /  日期核查样张",19)
pdf.line(45,430,490,430)
draw_text(pdf,115,345,"签订日期：2025年10月",15)
draw_text(pdf,115,312,"签署日期：2025年11月26日",15)
pdf.showPage()
pdf.save()
`,file]);
  const id=await uploadJob(s.keys.operator,file,{
    schema:{template:"purchase_contract"},native_text:"off",engines:["E10"],
    mode:"audit",languages:"chi_sim",repair:"auto",dpi:200,high_res_roi:true,
  });
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  await login(page,s.keys.reviewer);
  await page.goto(s.base+"/app/#/jobs/"+id+"/reviews");
  await page.getByRole("button",{name:"sign_date",exact:true}).click();
  const panel=page.locator(".review-panel");
  await panel.getByRole("button",{name:"Load evidence"}).click();
  const proof=panel.locator(".band-proof").first();
  await proof.getByRole("button",{name:"View 400 DPI input"}).click();
  await proof.getByRole("button",{name:"Crop line 2"}).click();
  await expect(proof.locator(".band-raster polygon")).toHaveCount(1);
  await expect.poll(()=>proof.locator(".band-raster").evaluate(el=>el.scrollLeft)).toBeGreaterThan(200);
  await proof.getByRole("button",{name:"Fit width"}).click();
  await page.getByRole("button",{name:"中文"}).click();
  await proof.evaluate(el=>el.scrollIntoView({block:"center"}));
  await page.screenshot({path:info.outputPath("line-focus-zh.png")});
  await proof.getByRole("button",{name:"裁片第 1 行"}).click();
  await expect(proof.locator(".band-raster")).toHaveAttribute("data-zoom","true");
});
