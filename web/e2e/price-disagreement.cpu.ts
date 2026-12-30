import {execFileSync} from "node:child_process";
import {writeFileSync} from "node:fs";
import {test,expect} from "@playwright/test";
import {api,login,state,uploadJob,waitJob} from "./helpers";
import type {EvidenceReceipt,JobResult} from "../src/api/types";

test("show the two page observations and localized crop even when spelling is damaged",async({page},info)=>{
  test.skip(!process.env.OMNIOCR_E2E_PPV5,"Requires local PP-OCRv5 models");
  const s=state(),file=info.outputPath("clause.pdf");
  execFileSync("../.venv/bin/python",["-c",`
from reportlab.pdfgen.canvas import Canvas
from omniocr.data_factory.synth import draw_text
from sys import argv
pdf=Canvas(argv[1],pagesize=(640,500),invariant=1)
pdf.setFillColorRGB(.02,.22,.19)
draw_text(pdf,34,425,"价格条款核对    /    采购金额",21)
pdf.line(34,402,597,402)
draw_text(pdf,34,339,"合同编号：PG-2094-018",17)
draw_text(pdf,34,248,"本合同价格为人民币（大写）玖万肆仟元整（￥94",20)
draw_text(pdf,34,218,"000）（含税）",20)
draw_text(pdf,34,55,"演示单页   /   核对原文与含税标记",13)
pdf.showPage()
pdf.save()
`,file]);
  const id=await uploadJob(s.keys.operator,file,{schema:{template:"purchase_contract"},native_text:"off",
    engines:["E10","E09"],languages:"chi_sim",mode:"audit",dpi:200,high_res_roi:true,repair:"auto"});
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  const original=await api<JobResult>(s.keys.operator,"GET","/api/v1/jobs/"+id+"/result?view=extracted");
  writeFileSync(info.outputPath("demo.json"),JSON.stringify(original));
  expect(original.fields.find(f=>f.name==="amount")?.normalized).toBeNull();
  await login(page,s.keys.reviewer);
  await page.goto(s.base+"/app/#/jobs/"+id+"/reviews");
  await page.getByRole("button",{name:"amount",exact:true}).click();
  const panel=page.locator(".review-panel");
  const query=page.waitForResponse(resp=>resp.url().endsWith("/evidence/query"));
  await panel.locator(".page-clues button").first().click();
  const receipt:EvidenceReceipt=await (await query).json();
  writeFileSync(info.outputPath("evidence.json"),JSON.stringify(receipt));
  const matrix=receipt.hits.find(h=>h.price_band)?.price_band?.comparison_rows;
  expect(matrix?.readings.map(r=>r.engine)).toEqual(["E09","E10","E10"]);
  expect(matrix?.readings[0]?.marker_unclear).toBeTruthy();
  expect(matrix?.readings[2]?.regional).toBe(true);
  expect(matrix?.readings[2]?.digits).toBe("94\n000");
  expect(receipt.amount_pair).toBeUndefined();
  await expect(panel.locator(".join-amount")).toHaveCount(0);
  const group=panel.locator(".gross-readings");
  await expect(group.locator(".gross-words mark").first()).toBeVisible();
  await group.getByRole("button").first().click();
  await expect(panel.getByLabel("Corrected value")).toHaveValue("");
  await group.getByRole("button").last().click();
  await expect(panel.getByLabel("Corrected value")).toHaveValue("");
  await page.getByRole("button",{name:"中文"}).click();
  await expect(group).toContainText("币种符号不清");
  await group.evaluate(el=>el.scrollIntoView({block:"center"}));
  await page.screenshot({path:info.outputPath("comparison.png")});
});
