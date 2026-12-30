import {execFileSync} from "node:child_process";
import {mkdirSync} from "node:fs";
import {expect,test} from "@playwright/test";
import {api,login,macTesseract555,state,uploadJob,waitJob} from "./helpers";

test("CPU amount with a missing digit cannot be accepted unchanged",async({page})=>{
  const s=state();
  if (!s.files.small_amount) throw new Error("CPU control PDF missing");
  const job=await uploadJob(s.keys.operator,s.files.small_amount,{
    native_text:"off",dpi:200,schema:{template:"purchase_contract"},languages:"auto",
  });
  expect(await waitJob(s.keys.operator,job)).toBe("succeeded");
  const result=await api<{fields:{name:string;reasons:string[];normalized:string|null}[]}>(
    s.keys.operator,"GET",`/api/v1/jobs/${job}/result`);
  const field=result.fields.find(f=>f.name==="amount");
  expect(field?.normalized).toBeNull();
  expect(field?.reasons).toContain("AMOUNT_DIGIT_COUNT_MISMATCH");
  await login(page,s.keys.reviewer);
  await page.goto(`${s.base}/app/#/jobs/${job}/timeline`);
  await page.locator('details[data-node="repair"] > summary').click();
  const card = page.locator(".repair-attempt").filter({hasText:"Proposed"});
  await expect(card).toHaveCount(1);
  await expect(card).toContainText("The reread found an extra digit");
  await expect(card).not.toContainText("135,788");
  await card.getByRole("button",{name:"Show reread area"}).click();
  await expect(page.locator(".wb-canvas rect.repair-target")).toBeVisible();
  await expect(page.locator(".wb-canvas rect.repair-region")).toBeVisible();
  await page.goto(`${s.base}/app/#/jobs/${job}/reviews`);
  await page.getByRole("button",{name:"amount",exact:true}).click();
  const panel=page.locator(".review-panel");
  await expect(panel).toContainText("Possible missing digit");
  await panel.getByRole("button",{name:"Load evidence"}).click();
  await expect(panel.getByRole("button",{name:"Accept",exact:true})).toBeDisabled();
  const comparison = panel.locator(".amount-reread");
  await expect(comparison).toContainText("35,788.40");
  await expect(comparison.locator("mark")).toHaveText("1");
  await expect(panel.getByLabel("Corrected value")).toHaveValue("");
  await comparison.getByRole("button",{name:"Locate reread"}).click();
  await page.getByRole("button",{name:"Source loupe"}).click();
  await expect(page.locator(".evidence-lens")).toBeInViewport();
  await page.getByRole("button",{name:"中文"}).click();
  const dir="../docs/audit/evidence/phase-33/web";
  mkdirSync(dir,{recursive:true});
  await comparison.evaluate(el => el.scrollIntoView({block:"center"}));
  await page.screenshot({path:dir+"/amount-reread-zh.png"});
  await page.getByRole("button",{name:"English"}).click();
  await comparison.getByRole("button",{name:"Use reread as draft"}).click();
  await expect(panel.getByLabel("Corrected value")).toHaveValue(s.truth.small_amount!.amount!);
  await expect(panel.getByRole("button",{name:"Accept",exact:true})).toBeDisabled();
  await panel.getByRole("button",{name:"Correct",exact:true}).click();
  await expect(panel.getByRole("status").filter({hasText:"Decision recorded"})).toBeVisible();
});

test("batch amount alerts keep the same job through two independent reviews", async ({page,browser})=>{
  const s=state();
  const batchKey="amount-alert-test-0001";
  const jobs:string[]=[];
  for(const file of ["采购合同-华东","采购合同-西南","采购合同-华北"] as const){
    const id=await uploadJob(s.keys.operator,s.files[file]!,{
      native_text:"off",dpi:200,schema:{template:"purchase_contract"},languages:"auto",
    },batchKey);
    jobs.push(id);
  }
  for(const job of jobs) expect(await waitJob(s.keys.operator,job)).toBe("succeeded");
  const info=await api<{batch_id:string}>(s.keys.operator,"GET",`/api/v1/jobs/${jobs[0]}`);
  const url=`${s.base}/app/#/jobs/batch/${info.batch_id}`;
  await login(page,s.keys.reviewer);
  await page.goto(url);
  const table=page.locator("table.data tbody");
  await expect(table.locator("tr")).toHaveCount(3);
  await expect(table.locator(".amount-flag")).toHaveCount(2);
  await page.getByLabel("Amount alert status").selectOption("pending");
  await expect(table.locator("tr")).toHaveCount(2);
  await expect(table).not.toContainText("华北");
  await table.locator("tr").filter({hasText:"华东"}).locator(".amount-flag").click();
  const panel=page.locator(".review-panel");
  await expect(page.getByLabel("Amount alerts only")).toBeChecked();
  await panel.getByRole("button",{name:"Load evidence"}).click();
  await panel.getByRole("button",{name:"Use reread as draft"}).click();
  await expect(panel.getByLabel("Corrected value")).toHaveValue("145080.32");
  await panel.getByRole("button",{name:"Correct",exact:true}).click();
  await expect(panel.getByRole("status").filter({hasText:"Decision recorded"})).toBeVisible();
  await page.locator(".amount-queue").getByRole("link",{name:/Next file/}).click();
  await expect(page).toHaveURL(new RegExp(jobs[1]+"/amounts$"));
  await panel.getByRole("button",{name:"Load evidence"}).click();
  await expect(panel.locator(".amount-reread")).toContainText("123,456.78");
  await expect(panel.getByLabel("Corrected value")).toHaveValue("");
  const other=await browser.newPage({viewport:{width:1440,height:900},locale:"en-US"});
  try {
    await login(other,s.keys.second!);
    await other.goto(url);
    const rows=other.locator("table.data tbody");
    await expect(rows.locator(".amount-flag[data-state=second]")).toHaveCount(1);
    await other.getByRole("button",{name:"中文"}).click();
    const dir="../docs/audit/evidence/phase-34/web";
    mkdirSync(dir,{recursive:true});
    await other.screenshot({path:dir+"/batch-amounts-zh.png"});
    await other.getByRole("button",{name:"English"}).click();
    await other.getByLabel("Amount alert status").selectOption("second");
    await expect(rows.locator("tr")).toHaveCount(1);
    await rows.locator(".amount-flag").click();
    await expect(other).toHaveURL(new RegExp(jobs[0]+"/amounts$"));
    const review=other.locator(".review-panel");
    await review.getByRole("button",{name:"Load evidence"}).click();
    await review.getByRole("button",{name:"Use proposed value"}).click();
    await review.getByRole("button",{name:"Correct",exact:true}).click();
    await expect(review.getByRole("status").filter({hasText:"Decision recorded"})).toBeVisible();
    await other.goto(url);
    await other.getByLabel("Amount alert status").selectOption("closed");
    await expect(rows.locator("tr")).toHaveCount(1);
    await expect(rows.locator(".amount-flag")).toHaveText("Amount alert · 1 closed");
    await expect(rows).toContainText("华东");
    await other.getByLabel("Amount alert status").selectOption("");
    await expect(rows.locator("tr")).toHaveCount(3);
    await other.getByRole("button",{name:"Select all results"}).click();
    await other.getByRole("checkbox",{name:"Include Excel summary"}).check();
    await expect(other.locator(".book-preview")).toContainText("Amount alerts (1)");
    await other.getByRole("button",{name:"中文"}).click();
    const output="../docs/audit/evidence/phase-35/web";
    mkdirSync(output,{recursive:true});
    await other.screenshot({path:output+"/batch-summary-zh.png"});
    const download = other.waitForEvent("download");
    await other.getByRole("button",{name:"打包下载（3 份）"}).click();
    const archive=await download;
    expect(archive.suggestedFilename()).toBe("omniocr-3-json-summary.zip");
    await other.locator(".batch-receipt summary").click();
    const hash=(await other.locator(".batch-receipt code").innerText()).slice(8);
    const verified=execFileSync("../.venv/bin/omniocr",["verify-export",(await archive.path())!,"--sha256",hash],{encoding:"utf8"});
    const manifest=JSON.parse(verified).manifest;
    expect(manifest.workbook).toMatchObject({path:"summary.xlsx",locale:"zh-CN"});
    expect(manifest.files).toHaveLength(3);
    await archive.saveAs("../var/phase35-preview/amount-review.zip");
    await other.getByRole("checkbox",{name:"附加 Excel 汇总表"}).uncheck();
    await expect(other.locator(".batch-receipt")).toHaveCount(0);
    const matrix = other.locator(".batch-steps");
    await expect(matrix.locator("tbody tr")).toHaveCount(3);
    await expect(matrix.locator(".step-peak")).toContainText("ms");
    const east = matrix.locator("tbody tr").filter({hasText:"华东"});
    await expect(east.locator(".step-run")).toHaveCount(9);
    await expect(east.locator(".step-review")).toHaveText("5 项待审核");
    const stepsDir="../docs/audit/evidence/phase-36/web";
    mkdirSync(stepsDir,{recursive:true});
    await other.screenshot({path:stepsDir+"/ade-batch-zh.png"});
    await east.locator('[data-stage="repair"]').click();
    await expect(other).toHaveURL(/timeline\/repair\/1$/);
    await expect(other.locator('details[data-node="repair"][data-attempt="1"]')).toHaveAttribute("open","");
    await other.reload();
    await other.locator("#api-key").fill(s.keys.second!);
    await other.locator("form button[type=submit]").click();
    await expect(other.locator('details[data-node="repair"][data-attempt="1"]')).toHaveAttribute("open","");
  } finally {
    await other.close();
  }
});

test("CNY conflict requires both readings and opens the printed amount in words",async({page})=>{
  const s=state();
  if (!s.files.cny_conflict) throw new Error("CNY comparison control PDF missing");
  const job=await uploadJob(s.keys.operator,s.files.cny_conflict,{
    native_text:"off",dpi:200,schema:{template:"purchase_contract"},languages:"auto",
  });
  expect(await waitJob(s.keys.operator,job)).toBe("succeeded");
  await login(page,s.keys.reviewer);
  await page.goto(`${s.base}/app/#/jobs/${job}/amounts`);
  const panel=page.locator(".review-panel");
  await expect(panel).toContainText("Written and numeric amounts disagree");
  await panel.getByRole("button",{name:"Load evidence"}).click();
  const comparison=panel.locator(".cny-check");
  await expect(comparison).toContainText("Amounts differ");
  await expect(comparison).toContainText("Converted ¥50000.00");
  await expect(panel.getByRole("button",{name:"Accept", exact:true})).toBeDisabled();
  const words=comparison.getByRole("button",{name:/In words/});
  await words.click();
  await expect(panel.locator("li[data-current=true]")).toContainText("伍万元整");
  await comparison.getByRole("button",{name:/In digits/}).click();
  await expect(panel.locator("li[data-current=true]")).toContainText("90000.00");
  await words.click();
  await expect(panel.getByLabel("Corrected value")).toHaveValue("");
  await page.getByRole("button",{name:"Source loupe"}).click();
  await expect(page.locator(".evidence-lens")).toContainText("伍万元整");
  await page.getByRole("button",{name:"中文"}).click();
  await comparison.evaluate(el=>el.scrollIntoView({block:"center"}));
  const dir="../docs/audit/evidence/phase-37/web";
  mkdirSync(dir,{recursive:true});
  await page.screenshot({path:dir+"/written-amount-zh.png"});
});

test("opt-in PDF region reread has a budgeted original crop",async({page})=>{
  const s=state();
  if (!s.files.small_amount) throw new Error("CPU control PDF missing");
  await login(page,s.keys.operator);
  await page.locator("nav a",{hasText:"Import"}).click();
  await page.locator("#up-file").setInputFiles(s.files.small_amount);
  await page.locator("#up-layer").selectOption("off");
  await page.locator("#up-schema").selectOption("purchase_contract");
  await page.locator("#up-dpi").selectOption("adaptive");
  const response=page.waitForResponse(r=>r.request().method()==="POST" && r.url().endsWith("/api/v1/jobs"));
  await page.getByRole("button",{name:"Submit",exact:true}).click();
  const job=(await (await response).json()).job_id;
  expect(await waitJob(s.keys.operator,job)).toBe("succeeded");
  await page.goto(`${s.base}/app/#/jobs/${job}/timeline`);
  await expect(page.locator(".ade-origins").first()).toContainText("Tesseract");
  const routing=page.locator(".route-analysis").first();
  await routing.locator("summary").click();
  await expect(routing).toContainText("First pass");
  await expect(routing).toContainText("Tesseract");
  await page.getByRole("button",{name:"中文"}).click();
  await routing.evaluate(e=>e.scrollIntoView({block:"center"}));
  mkdirSync("../docs/audit/evidence/phase-38/web",{recursive:true});
  await page.screenshot({path:"../docs/audit/evidence/phase-38/web/page-route-zh.png"});
  await page.getByRole("button",{name:"English",exact:true}).click();
  await page.locator('details[data-node="repair"] > summary').click();
  const card=page.locator(".repair-attempt").filter({hasText:"400 DPI"});
  await expect(card).toContainText("200 → 400 DPI");
  await card.getByRole("button",{name:"Show reread area"}).click();
  await page.getByRole("button",{name:"中文"}).click();
  await card.evaluate(e=>e.scrollIntoView({block:"center"}));
  const dir="../docs/audit/evidence/phase-38/web";
  mkdirSync(dir,{recursive:true});
  await page.screenshot({path:dir+"/original-roi-zh.png"});
});

test("benchmark sources enter the regular queue without automatic submission",async({page})=>{
  await login(page,state().keys.operator);
  await page.locator("nav a",{hasText:"Import"}).click();
  await page.getByRole("button",{name:"Load 5 synthetic PDFs"}).click();
  const queue=page.getByTestId("upload-queue");
  for(let i=1;i<=5;i++) await expect(queue).toContainText(`synthetic-${i}.pdf`);
  await expect(queue.locator("code.mono")).toHaveCount(0);
});

test("purchase receipt ties printed rows and mismatched total to source",async({page})=>{
  const s=state();
  const id=await uploadJob(s.keys.operator,s.files.receipt!,{
    native_text:"auto",schema:{template:"purchase_receipt"},languages:"auto",
  });
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  await login(page,s.keys.operator);
  await page.goto(`${s.base}/app/#/jobs/${id}/fields`);
  const check=page.locator(".receipt-check");
  await expect(check).toContainText("3 items");
  await expect(check).toContainText("313.23");
  await check.getByRole("button",{name:"line_items[1].unit_price · 30.50"}).click();
  await expect(page.locator('tr[aria-selected="true"]').first()).toContainText("unit_price");
  const held=check.getByRole("button",{name:"total · 295.50",exact:true});
  await expect(held).toHaveAttribute("data-alert","true");
  await held.click();
  await page.getByRole("button",{name:"中文"}).click();
  await check.evaluate(e=>e.scrollIntoView({block:"start"}));
  await page.screenshot({path:"../docs/audit/evidence/phase-39/web/receipt-zh.png"});
});

test("load paired receipt originals with explicit template and language",async({page})=>{
  await login(page,state().keys.operator);
  await page.locator("nav a",{hasText:"Import"}).click();
  await page.getByRole("button",{name:"Load 8 sample receipts"}).click();
  await expect(page.locator("#up-schema")).toHaveValue("purchase_receipt");
  await expect(page.locator("#up-dpi")).toHaveValue("250");
  await expect(page.locator("#up-layer")).toHaveValue("off");
  const queue=page.getByTestId("upload-queue");
  await expect(queue).toContainText("receipt-7.pdf");
  await expect(queue.getByRole("combobox",{name:"OCR language for receipt-7.pdf"})).toHaveValue("eng");
});

test("mixed batch auto templates explain evidence and allow a new revision",async({page})=>{
  const s=state();
  await login(page,s.keys.operator);
  await page.locator("nav a",{hasText:"Import"}).click();
  await page.locator("#up-file").setInputFiles([s.files.receipt!,s.files.small_amount!,s.files.invoice]);
  await page.locator("#up-schema").selectOption("auto");
  const hints=page.locator(".queue-dpi");
  await expect(hints.first()).toHaveText("250 DPI");
  const overrides=page.getByTestId("upload-queue").locator("tbody tr").last().getByRole("combobox",{name:/Extraction template for/});
  await overrides.selectOption("purchase_contract");
  await expect(hints.last()).toHaveText("200 DPI");
  await overrides.selectOption("inherit");
  await expect(hints.last()).toHaveText("250 DPI");
  await page.locator("#up-dpi").selectOption("200");
  await expect(hints.first()).toHaveText("200 DPI");
  await page.getByRole("button",{name:"Try 250 DPI for scanned Chinese PDFs"}).click();
  await expect(page.locator("#up-dpi")).toHaveValue("250");
  await page.locator("#up-layer").selectOption("auto");
  const queue=page.getByTestId("upload-queue");
  await queue.locator("tbody tr").last().getByRole("combobox",{name:/Extraction template for/}).selectOption("vat_invoice");
  await page.getByRole("button",{name:"Submit",exact:true}).click();
  await expect(queue.locator("code.mono")).toHaveCount(3);
  const jobs=await queue.locator("code.mono").allTextContents();
  for(const job of jobs) expect(await waitJob(s.keys.operator,job)).toBe("succeeded");
  await expect(queue.locator(".queue-options").first()).toContainText("Purchase receipt",{timeout:10000});
  await expect(queue.locator(".queue-options").nth(1)).toContainText("Purchase contract");
  await expect(queue.locator("code.mono")).toHaveCount(3);
  await expect(queue.locator("tbody tr").last()).toContainText("9/9",{timeout:10000});
  const dir="../docs/audit/evidence/phase-40/web";
  mkdirSync(dir,{recursive:true});
  await page.getByRole("button",{name:"中文"}).click();
  await page.screenshot({path:dir+"/mixed-batch.png"});
  await page.goto(`${s.base}/app/#/jobs/${jobs[0]}`);
  const route=page.locator(".template-route");
  await route.locator("summary").click();
  await expect(route).toContainText("设备采购收据");
  await expect(route.locator(".template-pages")).toContainText("项线索");
  await expect(page.locator(".receipt-check")).toBeVisible();
  await page.screenshot({path:dir+"/template-route.png"});
  await route.locator("select").selectOption("purchase_contract");
  const rerun=page.waitForResponse(r=>r.request().method()==="POST" && r.url().includes("/rerun?template=purchase_contract"));
  await route.getByRole("button",{name:"生成新版本"}).click();
  const next=await (await rerun).json();
  expect(next.rerun_of).toBe(jobs[0]);
  await expect(page).toHaveURL(new RegExp(next.job_id+"/timeline"));
  expect(await waitJob(s.keys.operator,next.job_id)).toBe("succeeded");
});

test("auto template previews a mixed PDF without pooling the fields",async({page})=>{
  const s=state();
  const id=await uploadJob(s.keys.operator,s.files.mixed_records!,{native_text:"auto",auto_template:true});
  expect(await waitJob(s.keys.operator,id)).toBe("partial");
  await login(page,s.keys.operator);
  await page.goto(`${s.base}/app/#/jobs/${id}`);
  await expect(page.getByText("Partial success: some pages failed")).toHaveCount(0);
  const panel=page.locator(".template-route");
  await panel.getByRole("button",{name:"Preview page 1 fields"}).click();
  await expect(panel).toContainText("CG-30001");
  await panel.locator(".template-pages button").nth(1).click();
  await expect(panel).not.toContainText("CG-30001");
  await panel.getByRole("button",{name:"Preview page 2 fields"}).click();
  await expect(panel).toContainText("HT-2026-1234");
  await panel.locator(".template-preview button").filter({hasText:"amount"}).first().click();
  await page.getByRole("button",{name:"中文"}).click();
  await page.screenshot({path:"../docs/audit/evidence/phase-40/web/page-preview.png"});
});

test("split records in one PDF, navigate evidence and retain the prior revision",async({page})=>{
  const s=state();
  const id=await uploadJob(s.keys.operator,s.files.mixed_records!,{native_text:"auto",auto_template:true});
  expect(await waitJob(s.keys.operator,id)).toBe("partial");
  await login(page,s.keys.operator);
  await page.goto(`${s.base}/app/#/jobs/${id}`);
  const split=page.locator(".record-split");
  await expect(split.locator("details")).toHaveAttribute("open","");
  await expect(split.locator(".split-preview button")).toHaveCount(2);
  const start=split.getByRole("checkbox").nth(1);
  await start.uncheck();
  await expect(split.locator(".split-preview button")).toHaveCount(1);
  await expect(split.locator("select")).toHaveCount(1);
  await start.check();
  await expect(split.locator(".split-preview button")).toHaveCount(2);
  await expect(split.locator("select").nth(1)).toHaveValue("purchase_contract");
  await split.getByRole("button",{name:"Show section index"}).click();
  await expect(split.locator(".record-outline")).toContainText("No section headings found");
  await split.locator(".record-editor button").nth(1).click();
  await page.getByRole("button",{name:"中文"}).click();
  await page.screenshot({path:"../docs/audit/evidence/phase-41/web/split.png"});
  const submitted=page.waitForResponse(r=>r.url().endsWith("/split"));
  await split.getByRole("button",{name:"按分段提取并新建版本"}).click();
  const response=await submitted;
  expect(response.status()).toBe(202);
  const job=(await response.json()).job_id;
  await expect(page).toHaveURL(new RegExp(job+"$"));
  expect(await waitJob(s.keys.operator,job)).toBe("succeeded");
  const list=page.locator(".field-list");
  const picker=split.locator(".record-picker>div button");
  await expect(picker).toHaveCount(2);
  await picker.nth(1).click();
  await expect(list).not.toContainText("records[0].");
  await list.getByText("records[1].contract_no",{exact:true}).click();
  await expect(list).toContainText("HT-2026-1234");
  await page.screenshot({path:"../docs/audit/evidence/phase-41/web/contract.png"});
  await picker.first().click();
  await expect(list).toContainText("records[0].receipt_no");
  await expect(list).not.toContainText("records[1].");
  await expect(page.locator(".receipt-check")).toBeVisible();
  await page.locator(".receipt-check button").first().click();
  await expect(list.locator('tr[aria-selected="true"]')).toContainText("records[0].line_items");
  await split.getByRole("button",{name:"全部单据"}).click();
  await expect(list).toContainText("records[1].contract_no");
  const prior=await api<{revision:number;fields:unknown[]}>(s.keys.operator,"GET",`/api/v1/jobs/${id}/result`);
  expect(prior.revision).toBe(1);
  expect(prior.fields).toEqual([]);
});

test("split batch guards stale selections and exports each record with source pages",async({page})=>{
  const s=state();
  const endpoint="/api/v1/exports/batch";
  const dir="../docs/audit/evidence/phase-42/web";
  mkdirSync(dir,{recursive:true});
  await login(page,s.keys.operator);
  await page.locator("nav a",{hasText:"Import"}).click();
  await page.locator("#up-file").setInputFiles([s.files.mixed_records!,s.files.invoice]);
  await page.locator("#up-schema").selectOption("auto");
  await page.locator("#up-layer").selectOption("auto");
  await page.getByRole("button",{name:"Submit",exact:true}).click();
  const queue=page.getByTestId("upload-queue");
  await expect(queue.locator("code.mono")).toHaveCount(2);
  const [old,invoice]=await queue.locator("code.mono").allTextContents();
  expect(await waitJob(s.keys.operator,old!)).toBe("partial");
  expect(await waitJob(s.keys.operator,invoice!)).toBe("succeeded");
  await queue.locator(".batch-open").click();
  await page.getByRole("button",{name:"Select all results"}).click();
  const result=await api<{document_id:string;revision:number;revision_sha256:string}>(s.keys.operator,"GET",`/api/v1/jobs/${old}/result`);
  const changed=await fetch(s.base+`/api/v1/documents/${result.document_id}/split`,{
    method:"POST",headers:{"Content-Type":"application/json",Authorization:`Bearer ${s.keys.operator}`,"Idempotency-Key":"split-batch-ui-"+old},
    body:JSON.stringify({revision:result.revision,revision_sha256:result.revision_sha256,ranges:[
      {start:0,end:1,template:"purchase_receipt"},{start:1,end:2,template:"purchase_contract"}]})
  });
  expect(changed.status).toBe(202);
  const job=(await changed.json()).job_id;
  expect(await waitJob(s.keys.operator,job)).toBe("succeeded");
  const zip=page.getByRole("button",{name:"Download ZIP (2 files)"});
  const stale=page.waitForResponse(r=>r.url().endsWith(endpoint));
  await zip.click();
  expect((await stale).status()).toBe(409);
  await page.getByRole("button",{name:"Refresh batch"}).click();
  await expect(page.locator(".record-link")).toContainText("v2 · 2 records");
  const stages=await page.locator(".batch-steps thead th").allTextContents();
  expect(stages.length).toBeGreaterThanOrEqual(10);
  const steps=page.locator(".batch-steps tbody tr");
  await expect(steps.first().locator(".step-reused")).toHaveCount(5);
  // A page comparison column can precede the first processing stage.
  const invoiceRow=steps.filter({has:page.getByRole("rowheader",{name:/invoice.pdf/})});
  await expect(invoiceRow.locator("a.step-run").first()).toHaveAttribute("data-stage","inspect");
  await expect(invoiceRow.locator("a.step-run").first()).toHaveAttribute("href",new RegExp(invoice!+"/timeline/inspect/"));
  await page.getByRole("button",{name:"Select all results"}).click();
  await page.getByRole("checkbox",{name:"Include Excel summary"}).check();
  await expect(page.locator(".book-preview")).toContainText("2 records, 0 skipped");
  await page.getByRole("button",{name:"中文"}).click();
  await page.screenshot({path:dir+"/batch.png"});
  const download=page.waitForEvent("download");
  await page.getByRole("button",{name:"打包下载（2 份）"}).click();
  const path=await (await download).path();
  execFileSync("../.venv/bin/python",["-c",`
import io,sys,zipfile,json,openpyxl
with zipfile.ZipFile(sys.argv[1]) as z:
    files=json.loads(z.read("manifest.json"))["files"]
    assert {f["job_id"] for f in files}==set(sys.argv[2:])
    book=openpyxl.load_workbook(io.BytesIO(z.read("summary.xlsx")))
    overview=list(book["批次总览"].values)
    assert len(overview)==3
    columns,receipt,contract=book["分段单据"].values
    assert receipt[2:7]==("2","当前版本","1","1","1")
    assert contract[2:7]==("2","当前版本","2","2","2")
    assert "HT-2026-1234" in contract and "CG-30001" in receipt
    assert "CG-30001" not in contract and "HT-2026-1234" not in receipt
    for row in list(book["证据定位"].values)[1:]:
        if row[2].startswith("records["):
            assert int(row[4])==1+int(row[2][8])
`,path!,job,invoice!]);
  await page.getByRole("button",{name:"English"}).click();
  await page.getByRole("checkbox",{name:"Include previous runs"}).check();
  await expect(page.locator(".current-link")).toContainText("Open current revision 2");
  await page.goto(`${s.base}/app/#/jobs/${old}`);
  await page.locator(".result-link a").click();
  await expect(page).toHaveURL(new RegExp(job+"$"));
  await page.getByRole("tab",{name:"Revisions"}).click();
  await expect(page.locator(".record-comparison")).toContainText("records[1]");
  await expect(page.locator(".comparison-job")).toHaveAttribute("href","#/jobs/"+old);
  await page.getByRole("button",{name:"中文"}).click();
  await page.screenshot({path:dir+"/versions.png"});
  await page.locator(".revision-diff").getByRole("button",{name:"records[1].contract_no",exact:true}).click();
  await expect(page.locator('.field-list tr[aria-selected="true"]')).toContainText("HT-2026-1234");
  await expect(page.locator('.record-picker button[aria-pressed="true"]')).toContainText("采购合同");
  await page.locator("nav a",{hasText:"导入"}).click();
  await expect(queue.locator("code.mono").first()).toHaveText(job);
  await expect(queue.locator(".queue-options").first()).toContainText("分段提取");
});

test("unclear amount prefix opens a source-bound draft without accepting it",async({page})=>{
  const s=state();
  if (!s.files.prefix_amount) throw new Error("Missing prefix example");
  const job=await uploadJob(s.keys.operator,s.files.prefix_amount,{
    native_text:"off",dpi:250,auto_template:true,languages:"chi_sim",
  });
  expect(await waitJob(s.keys.operator,job)).toBe("succeeded");
  await login(page,s.keys.reviewer);
  await page.goto(`${s.base}/app/#/jobs/${job}/amounts`);
  const panel=page.locator(".review-panel");
  await expect(panel).toContainText("Unclear amount prefix");
  await expect(panel).toContainText("Unrecognized number format");
  await panel.getByRole("button",{name:"Load evidence"}).click();
  const draft=panel.locator(".amount-reread");
  // The macOS 5.5.5 engine also drops the leading 1. Check both observed
  // passes, including the recovered digit, against the same print fixture.
  const macBuild=macTesseract555();
  await expect(draft.locator("strong")).toHaveText([macBuild?"半L07,340.19":"半L107,340.19","107,340.19"]);
  await expect(draft.locator("strong mark")).toHaveText("1");
  await expect(draft).toContainText("Draft only");
  await expect(panel.getByLabel("Corrected value")).toHaveValue("");
  await draft.getByRole("button",{name:"Locate reread"}).click();
  await draft.getByRole("button",{name:"Use reread as draft"}).click();
  await expect(panel.getByLabel("Corrected value")).toHaveValue("107340.19");
  await expect(panel.getByRole("button",{name:"Accept",exact:true})).toBeDisabled();
  await page.getByRole("button",{name:"Source loupe"}).click();
  await expect(page.locator(".evidence-lens")).toBeInViewport();
  await page.getByRole("button",{name:"中文"}).click();
  await draft.evaluate(el=>el.scrollIntoView({block:"center"}));
  const dir="../docs/audit/evidence/phase-43/web";
  mkdirSync(dir,{recursive:true});
  await page.screenshot({path:dir+"/prefix.png"});
});

test("sideways receipt preview becomes a new OCR revision only after confirmation",async({page},info)=>{
  const s=state();
  const file=info.outputPath("sideways.pdf");
  execFileSync("../.venv/bin/python",["-c",`
import pypdfium2 as pdfium,sys
from omniocr.data_factory.receipt import purchase_receipt
from contextlib import closing
with closing(pdfium.PdfDocument(purchase_receipt(seed=50457).pdf)) as doc:
    page=doc[0]
    page.set_rotation(90)
    page.close()
    doc.save(sys.argv[1])
`,file]);
  const id=await uploadJob(s.keys.operator,file,{native_text:"off",dpi:"auto",auto_template:true,languages:"auto"});
  expect(["partial","succeeded"]).toContain(await waitJob(s.keys.operator,id));
  await login(page,s.keys.operator);
  await page.goto(`${s.base}/app/#/jobs/${id}`);
  const rotate=page.getByRole("button",{name:"Rotate 90°"});
  await rotate.click();
  await page.getByRole("button",{name:"Reset preview"}).click();
  await expect(page.locator(".page-turns")).toHaveCount(0);
  for (let i=0;i<3;i++) await rotate.click();
  await expect(page.locator(".page-turn-list")).toContainText("Page 1 ↻ 270°");
  await page.getByRole("button",{name:"Fit width"}).click();
  await page.getByRole("button",{name:"中文"}).click();
  await expect(page.locator(".wb-canvas [data-rotation='270'] img").first()).toBeVisible();
  const dir="../docs/audit/evidence/phase-45/web";
  mkdirSync(dir,{recursive:true});
  await page.screenshot({path:dir+"/preview-zh.png"});
  const sent=page.waitForResponse(r=>r.url().endsWith("/jobs/"+id+"/page-turns"));
  await page.getByRole("button",{name:"确认方向并重新识别"}).click();
  const response=await sent;
  expect(response.status()).toBe(202);
  expect(response.request().postDataJSON()).toEqual({turns:{"0":270}});
  const newId=(await response.json()).job_id;
  expect(newId).not.toBe(id);
  expect(await waitJob(s.keys.operator,newId)).toBe("succeeded");
  await expect(page.locator(".turn-applied")).toContainText("270°");
  await page.goto(`${s.base}/app/#/jobs/${newId}/fields`);
  await expect(page.locator(".receipt-check")).toBeVisible();
  await page.getByRole("button",{name:"适应宽度"}).click();
  await page.screenshot({path:dir+"/receipt-zh.png"});
});

test("invoice prefix requires a cited reread even when the printed summary agrees",async({page},info)=>{
  const s=state();
  const file=info.outputPath("summary.pdf");
  execFileSync("../.venv/bin/python",["-c",`
import sys
from pathlib import Path
from omniocr.data_factory.invoice import generate_invoice
Path(sys.argv[1]).write_bytes(generate_invoice(814505,rows=3).pdf)
`,file]);
  const job=await uploadJob(s.keys.operator,file,{native_text:"off",dpi:250,auto_template:true,languages:"auto"});
  expect(await waitJob(s.keys.operator,job)).toBe("succeeded");
  await login(page,s.keys.reviewer);
  await page.goto(`${s.base}/app/#/jobs/${job}/amounts`);
  const panel=page.locator(".review-panel");
  await panel.getByRole("button",{name:"Load evidence"}).click();
  const draft=panel.locator(".amount-reread");
  await expect(draft).toContainText("matches the net plus tax readings");
  await expect(draft).toContainText("11,318.76");
  await expect(panel.getByLabel("Corrected value")).toHaveValue("");
  await draft.getByRole("button",{name:"Locate reread"}).click();
  await draft.getByRole("button",{name:"Use reread as draft"}).click();
  await expect(panel.getByLabel("Corrected value")).toHaveValue("11318.76");
  await expect(panel.getByRole("button",{name:"Accept",exact:true})).toBeDisabled();
  await page.getByRole("button",{name:"Source loupe"}).click();
  await expect(page.locator(".evidence-lens")).toBeInViewport();
  await page.getByRole("button",{name:"中文"}).click();
  await draft.evaluate(el=>el.scrollIntoView({block:"center"}));
  await page.screenshot({path:"../docs/audit/evidence/phase-45/web/summary-zh.png"});
});

test("batch auto-orientation keeps upright pages and shows the votes behind each correction",async({page},info)=>{
  const s=state();
  const file=info.outputPath("sideways-receipt.pdf");
  execFileSync("../.venv/bin/python",["-c",`
from contextlib import closing
import pypdfium2 as pdfium,sys
from omniocr.data_factory.receipt import purchase_receipt
with closing(pdfium.PdfDocument(purchase_receipt(seed=814503).pdf)) as doc:
    with closing(doc[0]) as p:
        p.set_rotation(270)
    doc.save(sys.argv[1])
`,file]);
  await login(page,s.keys.operator);
  await page.locator("nav a",{hasText:"Import"}).click();
  await page.locator("#up-file").setInputFiles([file,s.files.receipt!]);
  await page.locator("#up-schema").selectOption("auto");
  await page.locator("#up-layer").selectOption("off");
  const option=page.getByRole("checkbox",{name:"Auto-orient scans"});
  await expect(option).not.toBeChecked();
  await option.check();
  await page.getByRole("button",{name:"Submit",exact:true}).click();
  const queue=page.getByTestId("upload-queue");
  await expect(queue.locator("code.mono")).toHaveCount(2);
  const ids=await queue.locator("code.mono").allTextContents();
  for(const id of ids) expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  const rows=queue.locator(".orientation-link");
  await expect(rows).toHaveCount(2);
  await expect(rows.first()).toContainText("Rotated 1/1 pages");
  await expect(rows.last()).toContainText("Rotated 0/1 pages");
  const dir="../docs/audit/evidence/phase-46/web";
  mkdirSync(dir,{recursive:true});
  await page.getByRole("button",{name:"中文"}).click();
  await page.screenshot({path:dir+"/batch-zh.png"});
  await rows.first().click();
  await page.getByRole("button",{name:"自动校正 90°"}).click();
  await page.getByRole("button",{name:"适应宽度"}).click();
  const detail=page.locator(".direction-report");
  await expect(detail).toContainText("支持行数");
  await expect(detail.locator("[data-active=true]")).toContainText("90°");
  await expect(page.locator(".receipt-check")).toBeVisible();
  await page.screenshot({path:dir+"/orientation-zh.png"});
  await page.getByRole("button",{name:"English"}).click();
  await expect(detail).toContainText("Direction votes");
  await page.goto(`${s.base}/app/#/jobs/${ids[1]}`);
  await expect(page.getByRole("button",{name:"Upright"})).toBeVisible();
});

test("invoice label reread shows its source and keeps the number under review", async ({page},info)=>{
  const s=state();
  const file=info.outputPath("header.jpeg");
  execFileSync("../.venv/bin/python",["-c",`
import sys
from PIL import Image
from omniocr.data_factory.dataset import _render_page
from omniocr.data_factory.invoice import generate_invoice
image=Image.fromarray(_render_page(generate_invoice(526408,rows=3).pdf,250))
image.rotate(-90,expand=True).save(sys.argv[1],quality=92)
`,file]);
  const job=await uploadJob(s.keys.operator,file,{
    native_text:"off",dpi:"auto",auto_orient:true,auto_template:true,languages:"auto"
  });
  expect(await waitJob(s.keys.operator,job)).toBe("succeeded");
  await login(page,s.keys.reviewer);
  await page.goto(`${s.base}/app/#/jobs/${job}/timeline`);
  await page.locator('details[data-node="repair"] > summary').click();
  const card=page.locator(".repair-attempt").filter({hasText:"All digits match"});
  await expect(card).toContainText("still needs review");
  await expect(card).toContainText("Original row covered by reread");
  await expect(card).not.toContainText("97273095");
  await card.getByRole("button",{name:"Show reread area"}).click();
  await expect(page.locator(".wb-canvas rect.repair-target")).toBeVisible();
  await page.getByRole("button",{name:"中文"}).click();
  const detail=page.locator(".repair-attempt").filter({hasText:"两次数字逐位相同"});
  await detail.evaluate(el=>el.scrollIntoView({block:"center"}));
  await page.screenshot({path:"../docs/audit/evidence/phase-46/web/invoice-zh.png"});
});

test("CNY print shapes give an advisory conflict without replacing the evidence",async({page})=>{
  const s=state();
  const id=await uploadJob(s.keys.operator,s.files.cny_glyph!,{
    native_text:"off",dpi:200,schema:{template:"purchase_contract"},languages:"auto"
  });
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  await login(page,s.keys.reviewer);
  await page.goto(`${s.base}/app/#/jobs/${id}/amounts`);
  const panel=page.locator(".review-panel");
  await panel.getByRole("button",{name:"Load evidence"}).click();
  const comparison=panel.locator(".cny-check");
  const visual=comparison.locator(".written-visual");
  await expect(comparison).toContainText("Unable to compare");
  await expect(comparison).toContainText("12345.87");
  await expect(visual).toContainText("Possible conflict");
  await expect(visual).toContainText("壹万贰仟叁佰肆拾伍元陆角柒分");
  await expect(visual).toContainText("12345.67");
  await visual.getByRole("button",{name:"Locate reread"}).click();
  await expect(page.locator(".evidence-lens")).toBeInViewport();
  await expect(panel.locator("li[data-current=true]")).toContainText("金额大写");
  await expect(panel.getByRole("button",{name:"Accept",exact:true})).toBeDisabled();
  await expect(panel.getByLabel("Corrected value")).toHaveValue("");
  await page.getByRole("button",{name:"中文"}).click();
  await expect(visual).toContainText("与小写有冲突");
  await comparison.evaluate(el=>el.scrollIntoView({block:"center"}));
  const dir="../docs/audit/evidence/phase-49/web";
  mkdirSync(dir,{recursive:true});
  await page.screenshot({path:dir+"/written-zh.png"});
});

test("Automatic page language follows evidence and can be corrected without overwriting the source",async({page})=>{
  const s=state();
  const id=await uploadJob(s.keys.operator,s.files.receipt_en!,{languages:"auto",auto_template:true,dpi:"auto",native_text:"off"});
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  await login(page,s.keys.operator);
  await page.goto(`${s.base}/app/#/jobs/${id}/timeline`);
  await page.locator(".route-analysis summary").first().click();
  await expect(page.locator(".script-evidence")).toContainText("Latin shapes");
  const trigger=page.locator(".language-trigger");
  await expect(trigger).toContainText("English");
  await trigger.click();
  const panel=page.locator(".language-sheet");
  const choice=panel.locator("select");
  await choice.selectOption("chi_sim");
  await expect(panel).toContainText("Reprocess the original document");
  await page.getByRole("button",{name:"中文"}).click();
  await expect(panel).toContainText("自动选取");
  await page.locator(".route-analysis").first().evaluate(el=>el.scrollIntoView({block:"center"}));
  const dir="../docs/audit/evidence/phase-50/web";
  mkdirSync(dir,{recursive:true});
  await page.screenshot({path:dir+"/language-zh.png"});
  const response=page.waitForResponse(r=>r.request().method()==="POST"&&r.url().endsWith("/page-languages"));
  await panel.locator(".primary").click();
  const rerun=await response;
  expect(rerun.status()).toBe(202);
  const next=(await rerun.json()).job_id;
  expect(next).not.toBe(id);
  expect(await waitJob(s.keys.operator,next)).toBe("succeeded");
  await expect(trigger).toContainText("简体中文");
  await trigger.click();
  await expect(panel).toContainText("按页指定");
  await choice.selectOption("inherit");
  await panel.getByRole("button",{name:"清除修改"}).click();
  await expect(choice).toHaveValue("");
  const data=await api<{fields:{name:string;normalized:string|null}[]}>(s.keys.operator,"GET",`/api/v1/jobs/${id}/result`);
  expect(data.fields.find(f=>f.name==="tax_rate")?.normalized).toBe("6%");
});

test("Deskew a batch, compare linked evidence, then reprocess an untouched original",async({page},info)=>{
  const s=state();
  const file=info.outputPath("scan.pdf");
  execFileSync("../.venv/bin/python",["-c",`
import sys
from pathlib import Path
sys.path.insert(0,str(Path.cwd().parent))
from tools.evaluate_deskew import sample
from omniocr.data_factory.receipt import purchase_receipt
Path(sys.argv[1]).write_bytes(sample(purchase_receipt(9281,english=True).pdf,"pdf",-5.0))
`,file]);
  await login(page,s.keys.operator);
  await page.locator("nav a",{hasText:"Import"}).click();
  await page.locator("#up-file").setInputFiles([file,s.files.receipt!]);
  await page.locator("#up-schema").selectOption("auto");
  await page.locator("#up-layer").selectOption("off");
  const checkbox=page.locator("#up-deskew");
  await expect(checkbox).not.toBeChecked();
  await checkbox.check();
  await page.getByRole("button",{name:"Submit",exact:true}).click();
  const queue=page.getByTestId("upload-queue");
  await expect(queue.locator("code.mono")).toHaveCount(2);
  const ids=await queue.locator("code.mono").allTextContents();
  for(const id of ids) expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  const links=queue.locator(".deskew-link");
  await expect(links).toHaveCount(2);
  await expect(links.first()).toContainText("Deskewed 1/1 pages");
  await expect(links.last()).toContainText("Deskewed 0/1 pages");
  await page.getByRole("button",{name:"中文"}).click();
  await links.first().click();
  const trigger=page.locator(".deskew-trigger");
  await trigger.click();
  const panel=page.locator(".scan-compare");
  await expect(panel).toContainText("逆时针");
  await expect(panel.locator("svg image")).toHaveCount(2);
  const positions=await panel.locator("svg").evaluateAll(nodes=>nodes.map(el=>el.getBoundingClientRect()));
  expect(positions[0]!.right).toBeLessThan(positions[1]!.left);
  await panel.locator("#scan-line").selectOption({index:2});
  const regions=panel.locator("polygon");
  await expect(regions).toHaveCount(2);
  expect(await regions.first().getAttribute("points")).not.toBe(await regions.last().getAttribute("points"));
  const dir="../docs/audit/evidence/phase-51/web";
  mkdirSync(dir,{recursive:true});
  await page.screenshot({path:dir+"/compare-zh.png"});
  const svg=panel.locator("svg").first();
  const start=await svg.getAttribute("viewBox");
  await panel.getByRole("button",{name:"局部放大"}).click();
  await expect(svg).not.toHaveAttribute("viewBox",start!);
  await page.screenshot({path:dir+"/linked-zh.png"});
  await page.keyboard.press("Escape");
  await expect(panel).not.toBeVisible();
  await trigger.click();
  const response=page.waitForResponse(r=>r.request().method()==="POST"&&r.url().endsWith("/deskew"));
  await panel.locator(".primary").click();
  const rerun=await response;
  expect(rerun.status()).toBe(202);
  const next=(await rerun.json()).job_id;
  expect(next).not.toBe(ids[0]);
  expect(await waitJob(s.keys.operator,next)).toBe("succeeded");
  await trigger.click();
  await expect(panel.locator(".primary")).toContainText("启用纠偏并重跑");
  await page.keyboard.press("Escape");
  await page.goto(`${s.base}/app/#/jobs/${ids[0]}`);
  await trigger.click();
  await expect(panel.locator("svg")).toHaveCount(2);
  await expect(panel.locator(".primary")).toHaveCount(0);
});

test("CPU adjacent amount conflict disables the draft shortcut",async({page},info)=>{
  const s=state();
  const file=info.outputPath("adjacent-conflict.pdf");
  execFileSync("../.venv/bin/python",["-c",`
import sys
sys.path.insert(0,"..")
from tools.evaluate_contract_layouts import Canvas,A4,draw_text
doc=Canvas(sys.argv[1],pagesize=A4,invariant=1)
for i,line in enumerate(["采购合同","合同编号：HT-2026-0016","人民币（大写）壹仟","壹佰叁拾元整（￥1,180.00）（含税）"]):
    draw_text(doc,54,765-i*32,line,15)
doc.showPage()
doc.save()
`,file]);
  const id=await uploadJob(s.keys.operator,file,{schema:{template:"purchase_contract"},languages:"auto",native_text:"auto",dpi:200});
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  await login(page,s.keys.reviewer);
  await page.goto(s.base+"/app/#/jobs/"+id+"/reviews");
  await page.getByRole("button",{name:"amount",exact:true}).click();
  const panel=page.locator(".review-panel");
  await panel.locator(".page-clues button").filter({hasText:"Amount differs from words"}).click();
  await expect(panel.locator(".hits")).toContainText("Draft shortcut disabled");
  await expect(panel.locator(".hits")).toContainText("1,180.00");
  await expect(panel.locator(".split-draft")).toHaveCount(0);
  await expect(panel.getByLabel("Corrected value")).toHaveValue("");
  await page.getByRole("button",{name:"中文"}).click();
  const warning=panel.locator(".hits .review-warn").filter({hasText:"已停用一键填入"});
  for (const i of [1,0,1]){
    const button=warning.locator("button").nth(i);
    await button.click();
    await expect(button).toHaveAttribute("aria-pressed","true");
    await expect(page.locator(".evidence-lens")).toContainText(i===0?"壹仟":"1,180.00");
  }
  await warning.scrollIntoViewIfNeeded();
  await expect(warning).toBeInViewport();
  await page.screenshot({path:info.outputPath("adjacent-conflict.png")});
});
