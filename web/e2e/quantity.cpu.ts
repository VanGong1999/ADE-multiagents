import {execFileSync} from "node:child_process";
import {expect,test} from "@playwright/test";
import type {EvidenceReceipt} from "../src/api/types";
import {api,login,macTesseract555,state,uploadJob,waitJob} from "./helpers";

test("Invoice quantity review locates both readings in the same cell and records a correction",async({page},info)=>{
  test.skip(!process.env.OMNIOCR_E2E_PADDLE_DIR || !macTesseract555(),"Requires local PP-OCRv5 and Mac Tesseract 5.5.5");
  const file=info.outputPath("invoice.jpg");
  execFileSync("../.venv/bin/python",["-c",`
from pathlib import Path
from PIL import Image
from omniocr.data_factory.invoice import generate_invoice
from omniocr.intake.sandbox import run_worker
import sys
file=Path(sys.argv[1])
pdf=file.with_suffix(".pdf")
pdf.write_bytes(generate_invoice(26013,rows=4).pdf)
png=file.with_suffix(".png")
run_worker(["render",str(pdf),"application/pdf","0","150","25000000",str(png)])
with Image.open(png) as image:
    image.convert("RGB").save(file, dpi=(150,150), quality=75)
`,file]);
  const s=state(),key=s.keys.operator;
  const job=await uploadJob(key,file,{engines:["E04","E09"],mode:"audit",repair:"off",languages:"chi_sim+eng",
    native_text:"off",dpi:200,schema:{template:"vat_invoice"}},"invoice-qty-readings-01");
  expect(await waitJob(key,job)).toBe("succeeded");
  const {batch_id}=await api<{batch_id:string}>(key,"GET","/api/v1/jobs/"+job);
  await login(page,s.keys.reviewer);
  await page.goto(s.base+"/app/#/reviews/batch/"+batch_id);
  const filter=page.locator('[data-focus="quantity_overlap"]');
  await expect(filter).toContainText("Overlapping quantities");
  await filter.click();
  const rows=page.locator(".inbox-entry");
  await expect(rows).toHaveCount(2);
  await rows.filter({hasText:"Item 2 · Quantity"}).click();
  const panel=page.locator(".review-panel");
  const response=page.waitForResponse(r=>r.url().endsWith("/evidence/query")&&r.request().method()==="POST");
  await panel.getByRole("button",{name:"Load evidence"}).click();
  const receipt=await (await response).json() as EvidenceReceipt & {review_item_id:string; document_id:string};
  expect(receipt.coverage?.complete).toBe(true);
  const reviewer=s.keys.reviewer;
  const path="/api/v1/reviews/"+receipt.review_item_id;
  const item=await api<{etag:string;atom_id:string}>(reviewer,"GET",path);
  const partial=await api<EvidenceReceipt>(reviewer,"POST","/api/v1/documents/"+receipt.document_id+"/evidence/query",{
    review_item_id:receipt.review_item_id,query:{atoms:[item.atom_id]},
  });
  expect(partial.hits).toHaveLength(1);
  const denied=await page.request.post(s.base+path+"/decisions",{
    headers:{Authorization:"Bearer "+reviewer,"If-Match":item.etag,"Idempotency-Key":"quantity-incomplete-receipt"},
    data:{decision:"accept",receipt_id:partial.receipt_id},
  });
  expect(denied.status()).toBe(409);
  expect((await denied.json()).code).toBe("EVIDENCE_NOT_OBSERVED");
  const pair=panel.locator(".quantity-readings");
  const poly=page.locator(".inbox-image svg polygon").first();
  for(const [engine,text] of [["E04","1d)"],["E09","1"],["E04","1d)"]]){
    const hit=receipt.hits.find(h=>h.quantity_engine===engine);
    expect(hit?.text).toBe(text);
    const button=pair.getByRole("button",{name:"Locate "+(engine==="E04"?"PP-OCRv5":"Tesseract")+" in the original"});
    await button.click();
    await expect(button).toHaveAttribute("aria-pressed","true");
    await expect(poly).toHaveAttribute("points",hit!.polygon!.map(p=>p.join(",")).join(" "));
  }
  await expect(panel.getByLabel("Corrected value")).toHaveValue("");
  await page.getByRole("button",{name:"中文"}).click();
  await expect(pair).toContainText("同一数量格的两路读数");
  await pair.scrollIntoViewIfNeeded();
  await page.screenshot({path:info.outputPath("quantity.png")});
  await page.getByRole("button",{name:"English"}).click();
  // Deliberately enter a different test value to verify that extraction stays immutable.
  await panel.getByLabel("Corrected value").fill("8");
  await panel.getByRole("button",{name:"Correct",exact:true}).click();
  await expect(page.locator(".inbox-done")).toBeVisible();
  const quantity=async(view:string)=>{
    const data=await api<{fields:{name:string;normalized:string}[]}>(key,"GET","/api/v1/jobs/"+job+"/result?view="+view);
    return data.fields.find(f=>f.name==="line_items[1].quantity")?.normalized;
  };
  expect(await quantity("reviewed")).toBe("8");
  expect(await quantity("extracted")).toBe("1");
});
