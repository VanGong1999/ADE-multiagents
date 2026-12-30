import { execFileSync } from "node:child_process";
import { resolve } from "node:path";
import { readFileSync } from "node:fs";
import { expect, test } from "@playwright/test";
import { login, state } from "./helpers";

test("mixed uploads keep rejected files local and replace only the invalid row", async ({page})=>{
  const s=state();
  await login(page,s.keys.operator);
  await page.locator("nav a",{hasText:"Import"}).click();
  const jobs:string[]=[];
  page.on("request",request=>{
    if (new URL(request.url()).pathname==="/api/v1/jobs" && request.method()==="POST")
      jobs.push(request.headers()["idempotency-key"]??"");
  });
  await page.locator("#up-file").setInputFiles([
    {name:"contract.pdf",mimeType:"application/pdf",buffer:readFileSync(s.files.contract)},
    {name:"zero.jpg",mimeType:"image/jpeg",buffer:Buffer.alloc(0)},
    {name:"renamed.png",mimeType:"image/png",buffer:readFileSync(s.files.invoice)},
  ]);
  const queue=page.getByTestId("upload-queue");
  const row=(name:string)=>queue.locator("tbody tr").filter({hasText:name});
  await expect(row("zero.jpg")).toContainText("This file is empty");
  await expect(row("renamed.png")).toContainText("contains PDF data");
  await row("renamed.png").locator("select").first().selectOption("vat_invoice");
  await page.getByRole("button",{name:"Submit available files (1)"}).click();
  await expect(row("contract.pdf").locator("code.mono")).toBeVisible();
  const first=await row("contract.pdf").locator("code.mono").innerText();
  expect(jobs).toHaveLength(1);
  await expect(page.locator(".upload-submit button")).toBeDisabled();
  await page.getByLabel("Replace renamed.png",{exact:true}).setInputFiles(s.files.invoice);
  await expect(row("invoice.pdf").locator("select").first()).toHaveValue("vat_invoice");
  await page.getByRole("button",{name:"Remove zero.jpg"}).click();
  await page.getByRole("button",{name:"Submit",exact:true}).click();
  await expect(row("invoice.pdf").locator("code.mono")).toBeVisible();
  expect(jobs).toHaveLength(2);
  expect(new Set(jobs).size).toBe(2);
  await expect(row("contract.pdf").locator("code.mono")).toHaveText(first);
  await expect(row("invoice.pdf").locator(".status")).toHaveAttribute("data-value","succeeded",{timeout:90000});
});

test("local content comparison catches renamed copies without merging unrelated uploads", async ({page})=>{
  const s = state();
  await login(page,s.keys.operator);
  await page.locator("nav a",{hasText:"Import"}).click();
  const bytes = readFileSync(s.files.contract);
  const changed = Buffer.from(bytes);
  changed[changed.length-1] = changed[changed.length-1] === 10 ? 32 : 10;
  const pdf = (name:string, buffer:Buffer) => ({name,mimeType:"application/pdf",buffer});
  const input = page.locator("#up-file");
  await input.setInputFiles([pdf("first.pdf",bytes),pdf("other.pdf",changed)]);
  await input.setInputFiles([pdf("second.pdf",bytes)]);
  const queue = page.getByTestId("upload-queue");
  await expect(queue.locator("tbody tr").last()).toContainText("Same content as “first.pdf”");
  await page.getByRole("button",{name:"Remove first.pdf"}).click();
  await expect(queue.locator(".file-warning")).toHaveCount(0);
  await input.setInputFiles([pdf("renamed.pdf",bytes)]);
  await expect(queue.locator("tbody tr").last()).toContainText("Same content as “second.pdf”");
  await page.getByRole("button",{name:"Remove duplicate copies"}).click();
  await expect(queue.locator(".queue-file")).toHaveText(["other.pdf","second.pdf"]);
  await expect(queue.locator("code.mono")).toHaveCount(0);
});

test("storage pressure explains how to recover and keeps the pending file", async ({page}) => {
  const s = state();
  await login(page,s.keys.operator);
  await page.locator("nav a",{hasText:"Import"}).click();
  await page.locator("#up-file").setInputFiles(s.files.contract);
  await page.route("**/api/v1/jobs", route => route.request().method() === "POST"
    ? route.fulfill({status:503, json:{code:"STORAGE_PRESSURE",retryable:true}})
    : route.continue());
  await page.getByRole("button",{name:"Submit",exact:true}).click();
  const queue = page.getByTestId("upload-queue");
  await expect(queue.getByRole("alert")).toContainText("Free space");
  await expect(queue.getByRole("button",{name:"Retry",exact:true})).toBeVisible();
  await page.getByRole("button",{name:"中文"}).click();
  await expect(queue.getByRole("alert")).toContainText("存储配额");
  await expect(queue.locator(".queue-file")).toHaveCount(1);
});

test("serial upload pauses future submissions and resumes without repeating a job", async ({page}) => {
  const s = state();
  await login(page,s.keys.operator);
  await page.locator("nav a",{hasText:"Import"}).click();
  await page.locator("#up-file").setInputFiles([s.files.invoice,s.files.contract]);
  await page.getByRole("checkbox",{name:"Submit one file at a time"}).check();
  let hold = true;
  const posts:string[] = [];
  page.on("request", req => {
    if (req.method() === "POST" && new URL(req.url()).pathname === "/api/v1/jobs")
      posts.push(req.headers()["idempotency-key"]!);
  });
  await page.route(/\/api\/v1\/jobs\/job_[^/?]+$/, async route => {
    if (!hold) return route.continue();
    const id = new URL(route.request().url()).pathname.split("/").pop();
    await route.fulfill({json:{job_id:id,status:"running"}});
  });
  const submit = page.getByRole("button",{name:"Submit",exact:true});
  await submit.click();
  const ids = page.getByTestId("upload-queue").locator("tbody tr code.mono");
  await page.getByRole("button",{name:"Pause remaining uploads"}).click();
  await expect(page.locator(".serial-upload")).toContainText("Paused.");
  await expect(ids).toHaveCount(1);
  const original = await ids.first().innerText();
  expect(posts).toHaveLength(1);
  hold = false;
  await submit.click();
  await expect(ids).toHaveCount(2,{timeout:60000});
  await expect(ids.first()).toHaveText(original);
  expect(posts).toHaveLength(2);
  expect(new Set(posts).size).toBe(2);
});

test("local MinerU rechecks memory before sending bytes and can retry with another engine", async ({page})=>{
  const s = state();
  let posts = 0;
  let checks = 0;
  await page.route("**/api/v1/engines", async route=>{
    const entry = {kind:"local_cli",enabled_in_profile:true,dispatchable:true,provider_loaded:true};
    await route.fulfill({json:{engines:[
      {...entry,id:"E04",name:"PP-OCRv5",default:true},
      {...entry,id:"E01",name:"MinerU",input_scope:"local_raster",memory_ready:++checks===1},
    ]}});
  });
  await page.route("**/api/v1/jobs", async route=>{
    if(route.request().method()!=="POST")return route.continue();
    posts++;
    await route.fulfill({status:503,json:{code:"STORAGE_PRESSURE"}});
  });
  await login(page,s.keys.operator);
  await page.locator("nav a",{hasText:"Import"}).click();
  await page.locator("#up-file").setInputFiles(s.files.contract);
  await page.locator("#up-engine").selectOption("E01");
  await page.getByRole("button",{name:"Submit",exact:true}).click();
  const queue=page.getByTestId("upload-queue");
  await expect(queue.getByRole("alert")).toContainText("6 GiB");
  expect(posts).toBe(0);
  await page.locator("#up-engine").selectOption("E04");
  await queue.getByRole("button",{name:"Retry",exact:true}).click();
  await expect(queue.getByRole("alert")).toContainText("Free space");
  expect(posts).toBe(1);
});

test("pressure after preflight keeps the file and rechecks before another transfer", async ({page})=>{
  const s=state();
  let ready=true;
  const keys:string[]=[];
  await page.route("**/api/v1/engines", route=>route.fulfill({json:{engines:[
    {id:"E01",name:"MinerU",kind:"local_cli",enabled_in_profile:true,dispatchable:true,
      provider_loaded:true,input_scope:"local_raster",memory_ready:ready},
  ]}}));
  await page.route("**/api/v1/jobs", async route=>{
    if(route.request().method()!=="POST")return route.continue();
    keys.push(route.request().headers()["idempotency-key"] ?? "");
    ready=false;
    await route.fulfill({status:429,json:{code:"MINERU_MEMORY_PRESSURE",retryable:true}});
  });
  await login(page,s.keys.operator);
  await page.locator("nav a",{hasText:"Import"}).click();
  await page.locator("#up-file").setInputFiles(s.files.contract);
  await page.locator("#up-engine").selectOption("E01");
  await page.getByRole("button",{name:"Submit",exact:true}).click();
  const queue=page.getByTestId("upload-queue");
  await expect(queue.getByRole("alert")).toContainText("No new job");
  expect(keys).toHaveLength(1);
  expect(keys[0]).toBeTruthy();
  await queue.getByRole("button",{name:"Retry",exact:true}).click();
  await expect(queue.getByRole("alert")).toContainText("not uploaded");
  expect(keys).toHaveLength(1);
  ready=true;
  await queue.getByRole("button",{name:"Retry",exact:true}).click();
  await expect(queue.getByRole("alert")).toContainText("No new job");
  expect(keys).toEqual([keys[0],keys[0]]);
});

test("dual audit previews effective PDF policies and fixes only skipped audits", async ({page})=>{
  const s=state();
  const local={kind:"local_cli",enabled_in_profile:true,dispatchable:true,provider_loaded:true};
  await page.route("**/api/v1/engines",route=>route.fulfill({json:{engines:[
    {...local,id:"E04",name:"PP-OCRv5",default:true},
    {...local,id:"E09",name:"Tesseract",default:false},
    {...local,id:"E01",name:"MinerU",default:false,input_scope:"local_raster"},
  ]}}));
  const bodies:string[]=[];
  await page.route("**/api/v1/jobs",async route=>{
    if(route.request().method()!=="POST")return route.continue();
    bodies.push(route.request().postDataBuffer()!.toString());
    await route.fulfill({status:422,json:{code:"INVALID_OPTIONS"}});
  });
  await login(page,s.keys.operator);
  await page.locator("nav a",{hasText:"Import"}).click();
  await page.locator("#up-file").setInputFiles([s.files.contract,s.files.invoice,s.files.table]);
  await page.locator("#up-engine").selectOption("multi");
  const plan=page.getByTestId("upload-plan");
  await expect(plan).toContainText("Text cross-check 3");
  await expect(page.locator("#up-layer")).toHaveValue("verify");
  await page.locator("#up-engine").selectOption("E04");
  await expect(page.locator("#up-layer")).toHaveValue("profile");
  await page.locator("#up-engine").selectOption("multi");
  await page.locator("#up-dpi").selectOption("adaptive");
  await page.getByRole("checkbox",{name:"Skip automatic region rereads"}).check();
  await expect(page.locator("#up-dpi")).toHaveValue("200");
  await page.locator("#up-skip-repair").uncheck();
  await expect(page.locator("#up-dpi")).toHaveValue("adaptive");
  await page.locator("#up-skip-repair").check();
  await page.locator("#up-layer").selectOption("auto");
  const rows=page.getByTestId("upload-queue").locator("tbody tr");
  await rows.nth(1).locator('select[aria-label^="PDF text layer"]').selectOption("off");
  await rows.nth(2).locator('select[aria-label^="OCR engine"]').selectOption("E01");
  await expect(plan).toContainText("Image OCR only 2");
  await expect(plan).toContainText("Cross-check these PDFs (1)");
  await plan.getByRole("button").click();
  await expect(plan).toContainText("Text cross-check 1");
  await expect(plan.getByRole("button")).toHaveCount(0);
  await expect(page.locator("#up-layer")).toHaveValue("auto");
  await page.locator(".upload-submit button").click();
  await expect.poll(()=>bodies.length).toBe(3);
  for(const body of bodies){
    expect(body).toContain('"repair":"off"');
    expect(body).not.toContain("high_res_roi");
  }
  expect(bodies[0]).toContain('"native_text":"verify"');
  expect(bodies[0]).toContain('"engines":["E04","E09"]');
  expect(bodies[1]).toContain('"native_text":"off"');
  expect(bodies[2]).toContain('"native_text":"off"');
  expect(bodies[2]).toContain('"engines":["E01"]');
});

test("removing identical uploads preserves distinct extraction plans",async({page})=>{
  const s=state();
  await login(page,s.keys.operator);
  await page.locator("nav a",{hasText:"Import"}).click();
  const buffer=readFileSync(s.files.contract);
  await page.locator("#up-file").setInputFiles(["original","invoice","another","image","extra"].map(
    n=>({name:n+".pdf",mimeType:"application/pdf",buffer})));
  const queue=page.getByTestId("upload-queue");
  const remove=page.getByRole("button",{name:"Remove duplicate copies"});
  await expect(remove).toBeVisible();
  for(const name of ["invoice","another"])
    await page.getByLabel("Extraction template for "+name+".pdf",{exact:true}).selectOption("vat_invoice");
  await page.getByLabel("PDF text layer for image.pdf",{exact:true}).selectOption("off");
  await expect(queue.getByText(/Same settings, removable/)).toHaveCount(2);
  await expect(queue.getByText(/Keep this parsing plan/)).toHaveCount(2);
  await remove.click();
  expect(await queue.locator(".queue-file").allTextContents()).toEqual(["original.pdf","invoice.pdf","image.pdf"]);
  await expect(remove).toHaveCount(0);
  await expect(queue.locator(".file-warning")).toHaveCount(2);
  await page.getByLabel("Extraction template for invoice.pdf",{exact:true}).selectOption("inherit");
  await expect(remove).toBeVisible();
  await remove.click();
  await expect(queue.locator(".queue-file")).toHaveText(["original.pdf","image.pdf"]);
  await expect(page.getByLabel("PDF text layer for image.pdf",{exact:true})).toHaveValue("off");
  await expect(queue.locator("code.mono")).toHaveCount(0);
  const submissions:string[]=[];
  await page.route("**/api/v1/jobs",async route=>{
    const request=route.request();
    if(request.method()==="POST") submissions.push(request.postDataBuffer()!.toString());
    await route.continue();
  });
  await page.locator(".upload-submit button").click();
  await expect(queue.locator("code.mono")).toHaveCount(2);
  expect(new Set(await queue.locator("code.mono").allTextContents()).size).toBe(2);
  expect(submissions).toHaveLength(2);
  expect(submissions[0]).not.toContain('"native_text":"off"');
  expect(submissions[1]).toContain('"native_text":"off"');
});

test("same names with different bytes remain separate from renamed copies",async({page})=>{
  const s=state();
  await login(page,s.keys.operator);
  await page.locator("nav a",{hasText:"Import"}).click();
  const bytes=readFileSync(s.files.contract);
  const changed=Buffer.from(bytes);
  changed[changed.length-1]=changed[changed.length-1]! ^ 1;
  const pdf=(name:string,buffer:Buffer)=>({name,mimeType:"application/pdf",buffer});
  await page.locator("#up-file").setInputFiles([
    pdf("scan.pdf",bytes),pdf("scan.pdf",changed),pdf("copy.pdf",changed),
  ]);
  const queue=page.getByTestId("upload-queue");
  const rows=queue.locator("tbody tr");
  await expect(rows.nth(0)).toContainText("Same name 1/2");
  await expect(rows.nth(1)).toContainText("Same name 2/2");
  await expect(rows.nth(0)).toContainText("Different content");
  await expect(rows.nth(2)).toContainText("Same content as “scan.pdf”");
  await expect(rows.nth(2)).toContainText("Same name 2/2");
  await page.getByRole("button",{name:"Remove duplicate copies"}).click();
  await expect(queue.locator(".queue-file")).toHaveText(["scan.pdf","scan.pdf"]);
  await page.getByRole("button",{name:"Remove scan.pdf"}).first().click();
  await expect(queue.locator(".queue-file")).toHaveCount(1);
  await expect(queue).not.toContainText("Same name");
});

test("a lost upload response reconciles the original job before a template change", async ({page})=>{
  const s=state();
  await login(page,s.keys.operator);
  await page.locator("nav a",{hasText:"Import"}).click();
  await page.locator("#up-file").setInputFiles([s.files.contract,s.files.invoice]);
  const queue=page.getByTestId("upload-queue");
  const row=queue.locator("tbody tr").filter({hasText:"invoice.pdf"});
  const submitted:string[]=[];
  await page.evaluate(()=>{
    const send=window.fetch.bind(window);
    let accepted=0;
    window.fetch=async(input,opts)=>{
      const response=await send(input,opts);
      if(opts?.method==="POST" && new URL(response.url).pathname==="/api/v1/jobs" &&
          response.status===202 && ++accepted===2){
        await response.arrayBuffer();
        throw new TypeError("Response lost after commit");
      }
      return response;
    };
  });
  page.on("response",async response=>{
    if(new URL(response.url()).pathname==="/api/v1/jobs" && response.request().method()==="POST" && response.ok())
      submitted.push((await response.json()).job_id);
  });
  await page.getByRole("button",{name:"Submit",exact:true}).click();
  const retry=row.getByRole("button",{name:"Retry",exact:true});
  await expect(retry).toBeVisible();
  await expect.poll(()=>submitted.length).toBe(2);
  await row.getByRole("combobox",{name:"Extraction template for invoice.pdf"}).selectOption("vat_invoice");
  await page.route("**/api/v1/uploads/receipts", route=>route.abort(),{times:1});
  await retry.click();
  await expect(row).toContainText("Could not verify the upload receipt");
  expect(submitted).toHaveLength(2);
  await retry.click();
  await expect(row.locator("code.mono")).toHaveText(submitted[1]!,{timeout:10000});
  expect(submitted).toHaveLength(2);
  await expect(row).toContainText("Already received");
  await expect(queue.locator("tbody tr code.mono")).toHaveText(submitted);
});

test("the ZIP matches the queue with a rejected image and a deselected invoice",async({page})=>{
  const s=state();
  await login(page,s.keys.operator);
  await page.locator("nav a",{hasText:"Import"}).click();
  await page.locator("#up-file").setInputFiles([
    {name:"contract.pdf",mimeType:"application/pdf",buffer:readFileSync(s.files.contract)},
    {name:"empty.png",mimeType:"image/png",buffer:Buffer.alloc(0)},
    {name:"invoice.pdf",mimeType:"application/pdf",buffer:readFileSync(s.files.invoice)},
  ]);
  const queue=page.getByTestId("upload-queue");
  await page.getByRole("button",{name:"Submit available files (2)"}).click();
  const invoice=queue.getByRole("checkbox",{name:"Include invoice.pdf in download"});
  await expect(queue.getByRole("checkbox",{name:"Include contract.pdf in download"})).toBeChecked();
  await invoice.uncheck();
  const omitted=queue.locator(".download-omissions");
  await expect(omitted).toContainText("ZIP includes 1 of 3 listed files");
  await omitted.locator("summary").click();
  await expect(omitted.locator("button")).toHaveCount(2);
  await expect(omitted.locator("button").last()).toContainText("Not selected");
  await omitted.getByRole("button",{name:/empty.png/}).click();
  await expect(queue.locator("tbody tr").nth(1)).toBeFocused();
  const ids=await queue.locator("tbody tr code.mono").allInnerTexts();
  expect(ids).toHaveLength(2);
  for(const n of [1,2]){
    if(n===2)await invoice.check();
    await expect(omitted).toContainText("ZIP includes "+n+" of 3 listed files");
    const [zip]=await Promise.all([page.waitForEvent("download"),queue.locator(".batch-export-bar button.primary").click()]);
    const verified=execFileSync(resolve("../.venv/bin/omniocr"),["verify-export",(await zip.path())!],{encoding:"utf8"});
    expect(JSON.parse(verified).manifest.files.map((f:{job_id:string})=>f.job_id)).toEqual(ids.slice(0,n));
  }
  await page.getByRole("button",{name:"Remove empty.png"}).click();
  await expect(omitted).toHaveCount(0);
  await queue.locator(".batch-open").click();
  await page.locator(".job-list").getByRole("checkbox",{name:"Include contract.pdf in download"}).check();
  const missing=page.locator(".download-omissions:visible");
  await expect(missing).toContainText("ZIP includes 1 of 2 listed files");
  await missing.locator("summary").click();
  await missing.getByRole("button",{name:/invoice.pdf/}).click();
  await expect(page.locator(".job-list tbody tr").filter({hasText:"invoice.pdf"})).toBeFocused();
});

test("pending OCR readings are opt-in and preserve the Excel summary after a size error",async({page})=>{
  const s=state();
  await login(page,s.keys.operator);
  await page.locator("nav a",{hasText:"Import"}).click();
  await page.locator("#up-file").setInputFiles([s.files.hybrid_multi,s.files.hybrid]);
  await page.locator("#up-layer").selectOption("auto");
  await page.getByRole("combobox",{name:"PDF text layer for hybrid.pdf",exact:true}).selectOption("off");
  await page.getByRole("button",{name:"Submit",exact:true}).click();
  const queue=page.getByTestId("upload-queue");
  await expect(queue.locator("tbody tr .status[data-value=succeeded]")).toHaveCount(2,{timeout:90000});
  const excel=queue.getByRole("checkbox",{name:"Include Excel summary"});
  const conflicts=queue.getByRole("checkbox",{name:"Include OCR conflicts"});
  await expect(conflicts).toHaveCount(0);
  await excel.check();
  await expect(conflicts).not.toBeChecked();
  await conflicts.check();
  await expect(queue.getByTestId("export-check")).toContainText("pending source differences");
  await page.route("**/api/v1/exports/batch",async route=>{
    expect(route.request().postDataJSON()).toMatchObject({include_ocr_conflicts:true,workbook_locale:"en"});
    await route.fulfill({status:422,json:{code:"EXPORT_TOO_LARGE"}});
  },{times:1});
  const download=queue.locator(".batch-export-bar button.primary");
  await download.click();
  await queue.getByRole("button",{name:"Remove OCR conflicts"}).click();
  await expect(excel).toBeChecked();
  await expect(conflicts).not.toBeChecked();
  await conflicts.check();
  const [zip]=await Promise.all([page.waitForEvent("download"),download.click()]);
  execFileSync(resolve("../.venv/bin/python"),["-c",`
import sys,io,zipfile,openpyxl
with zipfile.ZipFile(sys.argv[1]) as z:
    book=openpyxl.load_workbook(io.BytesIO(z.read('summary.xlsx')))
    rows=list(book["OCR conflicts"].values)[1:]
    assert rows and {r[1] for r in rows}=={"hybrid_multi.pdf"}
    assert all(r[13] and r[14] for r in rows)
`,(await zip.path())!]);
  await expect(queue.locator(".batch-receipt")).toBeVisible();
  await conflicts.uncheck();
  await expect(queue.locator(".batch-receipt")).toHaveCount(0);
});

test("a pending ZIP cannot download an earlier selection and can be stopped and retried",async({page})=>{
  const s=state();
  await login(page,s.keys.operator);
  await page.locator("nav a",{hasText:"Import"}).click();
  await page.locator("#up-file").setInputFiles([s.files.contract,s.files.invoice]);
  const queue=page.getByTestId("upload-queue");
  await page.getByRole("button",{name:"Submit",exact:true}).click();
  await expect(queue.locator('tbody tr .status[data-value="succeeded"]')).toHaveCount(2,{timeout:90000});
  const download=queue.locator(".batch-export-bar button.primary");
  const excel=queue.getByRole("checkbox",{name:"Include Excel summary"});
  await excel.check();
  const saved:string[]=[];
  page.on("download",file=>saved.push(file.suggestedFilename()));
  const counts:number[]=[];
  let release!:()=>void;
  const gate=new Promise<void>(resolve=>{release=resolve;});
  await page.route("**/api/v1/exports/batch",async route=>{
    counts.push(route.request().postDataJSON().job_ids.length);
    if(counts.length>2)return route.continue();
    await gate;
    await route.fulfill({status:200,body:"obsolete",contentType:"application/zip"});
  });
  try {
    await download.click();
    await expect.poll(()=>counts.length).toBe(1);
    await queue.getByRole("checkbox",{name:"Include invoice.pdf in download"}).uncheck();
    await expect(queue.getByRole("status").filter({hasText:"ZIP download stopped"})).toBeVisible({timeout:4000});
    await expect(excel).toBeChecked();
    await download.click();
    await expect.poll(()=>counts.length).toBe(2);
    await queue.getByRole("button",{name:"Stop download"}).click();
    await expect(download).toBeEnabled();
    await expect(queue.locator(".batch-receipt")).toHaveCount(0);
  } finally {release();}
  const [zip]=await Promise.all([page.waitForEvent("download"),download.click()]);
  expect(await zip.failure()).toBeNull();
  expect(counts).toEqual([2,1,1]);
  expect(saved).toEqual(["omniocr-1-json-summary.zip"]);
  const verified=execFileSync(resolve("../.venv/bin/omniocr"),["verify-export",(await zip.path())!],{encoding:"utf8"});
  const ids=await queue.locator("tbody tr code.mono").allInnerTexts();
  expect(ids).toHaveLength(2);
  expect(JSON.parse(verified).manifest.files.map((f:{job_id:string})=>f.job_id)).toEqual([ids[0]]);
  await expect(queue.locator(".batch-receipt")).toBeVisible();
  await expect(queue.getByText(/ZIP download stopped/)).toHaveCount(0);
});

test("corrected copies replace failed PDFs in the queue without resending good jobs",async({page},info)=>{
  const s=state();
  const locked=info.outputPath("locked.pdf");
  execFileSync("../.venv/bin/python",["-c",`
import sys
from pathlib import Path
from omniocr.data_factory.synth import encrypted_pdf
Path(sys.argv[1]).write_bytes(encrypted_pdf(258))
`,locked]);
  await login(page,s.keys.operator);
  await page.locator("nav a",{hasText:"Import"}).click();
  const keys:string[]=[];
  page.on("request",req=>{
    if(req.method()==="POST" && new URL(req.url()).pathname==="/api/v1/jobs")
      keys.push(req.headers()["idempotency-key"]??"");
  });
  const input=page.locator("#up-file");
  await input.setInputFiles([s.files.contract,locked]);
  await input.setInputFiles({name:"damaged.pdf",mimeType:"application/pdf",buffer:Buffer.from("%PDF-1.7\ntruncated")});
  const queue=page.getByTestId("upload-queue");
  const row=(name:string)=>queue.locator("tbody tr").filter({hasText:name});
  await row("locked.pdf").locator("select").first().selectOption("vat_invoice");
  await page.getByRole("button",{name:"Submit",exact:true}).click();
  await expect(row("contract.pdf").locator(".status")).toHaveAttribute("data-value","succeeded",{timeout:60000});
  await expect(row("damaged.pdf")).toContainText("PDF_CORRUPT",{timeout:60000});
  await expect(row("locked.pdf")).toContainText("PASSWORD_REQUIRED",{timeout:60000});
  await expect(row("locked.pdf")).toContainText("unlocked copy");
  await expect(row("damaged.pdf")).toContainText("Export a fresh PDF");
  const good=await row("contract.pdf").locator("code.mono").innerText();
  const old=await row("locked.pdf").locator("code.mono").innerText();
  const batch=await queue.locator(".batch-open").getAttribute("href");
  await expect(row("contract.pdf").locator("input[type=file]")).toHaveCount(0);
  await expect(row("damaged.pdf").locator("input[type=file]")).toHaveCount(1,{timeout:3000});
  await page.getByRole("button",{name:"中文"}).click();
  await row("locked.pdf").scrollIntoViewIfNeeded();
  await page.screenshot({path:info.outputPath("replace.png")});
  await page.getByRole("button",{name:"English"}).click();
  await row("locked.pdf").locator("input[type=file]").setInputFiles(s.files.invoice);
  const fixed=row("invoice.pdf");
  await expect(fixed.locator("select").first()).toHaveValue("vat_invoice");
  await expect(fixed.locator(".recovery-history a")).toHaveAttribute("href",new RegExp(old));
  expect(keys).toHaveLength(3);
  await page.getByRole("button",{name:"Submit",exact:true}).click();
  await expect(fixed.locator("td").nth(2).locator(".status").first()).toHaveAttribute("data-value","succeeded",{timeout:60000});
  await expect(fixed.locator("code.mono")).not.toHaveText(old);
  await expect(fixed.locator(".recovery-history a")).toHaveAttribute("href",new RegExp(old));
  await expect(fixed.locator("input[type=file]")).toHaveCount(0);
  await expect(row("contract.pdf").locator("code.mono")).toHaveText(good);
  await expect(queue.locator(".batch-open")).toHaveAttribute("href",batch!);
  expect(keys).toHaveLength(4);
  expect(new Set(keys).size).toBe(4);
});

test("serial upload continues past a definite file refusal",async({page})=>{
  const s=state();
  await login(page,s.keys.operator);
  await page.locator("nav a",{hasText:"Import"}).click();
  let posts=0;
  await page.route("**/api/v1/jobs",async route=>{
    if(route.request().method()!=="POST" || ++posts>1)return route.continue();
    await route.fulfill({status:413,json:{code:"FILE_TOO_LARGE",retryable:false}});
  });
  await page.locator("#up-file").setInputFiles([s.files.invoice,s.files.contract]);
  await page.getByRole("checkbox",{name:"Submit one file at a time"}).check();
  await page.getByRole("button",{name:"Submit",exact:true}).click();
  await expect(page.getByLabel("Replace invoice.pdf",{exact:true})).toHaveCount(1);
  await expect.poll(()=>posts,{timeout:4000}).toBe(2);
  await expect(page.getByTestId("upload-queue").locator("tbody tr code.mono")).toHaveCount(1);
});
