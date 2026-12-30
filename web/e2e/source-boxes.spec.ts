import {expect,test} from "@playwright/test";
import {api,login,state,uploadJob,waitJob} from "./helpers";
import type {EvidenceReceipt} from "../src/api/types";

test("Reviewer can locate each measured source and return to the merged line in either review view",async({page})=>{
  const s=state(),key=s.keys.operator;
  const job=await uploadJob(key,s.files.hybrid_multi,
    {native_text:"auto",engines:["FIXTURE"],repair:"off"},"source-box-batch");
  expect(await waitJob(key,job)).toBe("succeeded");
  const {batch_id}=await api<{batch_id:string}>(key,"GET","/api/v1/jobs/"+job);
  await login(page,s.keys.reviewer);
  for(const batch of [false,true]){
    if(batch){
      await page.goto(s.base+"/app/#/jobs/batch/"+batch_id);
      await page.locator(".batch-review-open:visible").click();
      await page.getByLabel("Review category").selectOption("conflict");
      await page.locator(".inbox-entry").first().click();
    }else{
      await page.goto(s.base+"/app/#/jobs/"+job+"/reviews");
      await page.getByRole("row").filter({hasText:"Recognition sources disagree"})
        .getByRole("button",{name:"Page 1"}).click();
    }
    const panel=page.locator(".review-panel");
    const query=page.waitForResponse(r=>r.url().endsWith("/evidence/query")&&r.request().method()==="POST");
    await panel.getByRole("button",{name:"Load evidence"}).click();
    const receipt=await (await query).json() as EvidenceReceipt;
    const current=panel.locator(".hits li[data-current=true]");
    const hit=receipt.hits.find(h=>h.review_required)!;
    const highlight=page.locator(batch?".inbox-image svg polygon":"polygon[data-evidence]").first();
    const points=(poly:NonNullable<typeof hit.polygon>)=>poly.map(p=>p.join(",")).join(" ");
    const line=points(hit.polygon!);
    await expect(highlight).toHaveAttribute("points",line);
    const readings=hit.readings!.filter(r=>r.polygon);
    expect(readings).toHaveLength(2);
    expect(readings.some(r=>points(r.polygon!)!==line)).toBeTruthy();
    for(const source of readings){
      const button=current.getByRole("button",{name:"Locate "+source.engine+" source box"});
      await button.click();
      await expect(highlight).toHaveAttribute("points",points(source.polygon!));
      await expect(button).toHaveAttribute("aria-pressed","true");
      await button.click();
      await expect(highlight).toHaveAttribute("points",line);
    }
    await current.locator(".source-box").last().click();
    await panel.getByRole("button",{name:"Next difference"}).click();
    await expect(panel.locator('.source-box[aria-pressed=true]')).toHaveCount(0);
    await expect(highlight).not.toHaveAttribute("points",line);
  }
});

test("Number focus opens the affected file, highlights numeric evidence and keeps other differences accessible",async({page})=>{
  const s=state(),key=s.keys.operator;
  const job=await uploadJob(key,s.files.hybrid_multi,
    {native_text:"auto",engines:["FIXTURE"],repair:"off"},"number-focus-batch");
  expect(await waitJob(key,job)).toBe("succeeded");
  const {batch_id}=await api<{batch_id:string}>(key,"GET","/api/v1/jobs/"+job);
  await login(page,s.keys.reviewer);
  await page.goto(s.base+"/app/#/jobs/batch/"+batch_id);
  await page.locator(".batch-review-open:visible").click();
  const focus=page.locator('[data-focus="ocr_numbers"]');
  await expect(focus).toContainText("Number differences");
  await expect(focus.locator("b")).toHaveText("1");
  await page.getByRole("button",{name:"Review by file"}).click();
  await page.getByRole("button",{name:"By field"}).click();
  await page.locator('[data-metric="ocr_numbers"] button').click();
  await expect(focus).toHaveAttribute("aria-pressed","true");
  await expect(page.locator(".inbox-entry")).toHaveCount(1);
  const panel=page.locator(".review-panel");
  await panel.getByRole("button",{name:"Load evidence"}).click();
  const jump=panel.locator(".jump-numbers");
  const row=panel.locator("li[data-current=true]");
  await expect(jump).toContainText("(3)");
  await expect(row).toContainText("HT-2025-9999");
  await jump.click();
  await expect(row.locator(".review-alternative mark")).toHaveCount(2);
  await expect(row.locator('[data-differs=true] mark')).toHaveText("18,600.00");
  await jump.click();
  await expect(row).toContainText("2023-09-17");
  await jump.click();
  await expect(row).toContainText("HT-2025-9999");
  await expect(panel.locator(".hits li:visible")).toHaveCount(3);
});
