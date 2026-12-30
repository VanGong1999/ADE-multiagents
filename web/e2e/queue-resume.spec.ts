import { readFileSync } from "node:fs";
import { expect, test } from "@playwright/test";
import { api, login, state } from "./helpers";

test("resume a partially accepted import after a lost response with same-name originals",async({page},info)=>{
  const s = state();
  await login(page,s.keys.operator);
  await page.locator("nav a",{hasText:"Import"}).click();
  const originals = [s.files.contract,s.files.table,s.files.invoice].map(path=>({
    name:"sample.pdf",mimeType:"application/pdf",buffer:readFileSync(path)
  }));
  await page.locator("#up-file").setInputFiles(originals);
  await page.locator("#up-exact").check();
  const last = page.getByTestId("upload-queue").locator("tbody tr").last();
  await last.locator("select").nth(0).selectOption("vat_invoice");
  await last.locator("select").nth(1).selectOption("eng");
  const keys: string[]=[];
  let batch = "";
  let options = "";
  await page.route(url=>url.pathname==="/api/v1/jobs",async route=>{
    const req=route.request();
    if(req.method()!=="POST") return route.continue();
    keys.push(req.headers()["idempotency-key"]!);
    if(keys.length===2){
      const accepted=await route.fetch();
      expect(accepted.status()).toBe(202);
      batch=(await accepted.json()).batch_id;
      return route.fulfill({status:503,json:{code:"RESPONSE_LOST"}});
    }
    if(keys.length===3) options = req.postDataBuffer()!.toString("latin1");
    return route.continue();
  });
  await page.getByRole("button",{name:"Submit",exact:true}).click();
  await expect(page.getByTestId("upload-queue")).toContainText("RESPONSE_LOST");
  const stored=await page.evaluate(()=>Object.entries(sessionStorage).find(([k])=>k.startsWith("omniocr.upload."))?.[1]);
  expect(stored).toBeTruthy();
  expect(stored).not.toContain("sample.pdf");
  expect(stored).not.toContain(s.keys.operator);
  const resume=page.getByTestId("resume");
  const refresh=async()=>{
    await page.reload();
    await page.locator("#api-key").fill(s.keys.operator);
    await page.locator("form button[type=submit]").click();
    await expect(resume.locator("tbody tr")).toHaveCount(3);
  };
  await refresh();
  await expect(resume.locator("h2")).toHaveText("Submitted 2 of 3 files");
  expect(keys).toHaveLength(2);
  const modified = {...originals[2]!,buffer:Buffer.concat([originals[2]!.buffer,Buffer.from("changed")])};
  await page.locator("#resume-files").setInputFiles([originals[0]!,modified]);
  await expect(resume).toContainText("Skipped 2");
  await expect(resume.locator("button.primary:visible")).toBeDisabled();
  await page.locator("#resume-files").setInputFiles([...originals].reverse());
  await expect(resume.locator("button.primary:visible")).toBeEnabled();
  await expect(resume.locator("tbody .batch-progress")).toHaveCount(2);
  await page.getByRole("button",{name:"中文"}).click();
  await page.screenshot({path:info.outputPath("resume.png")});
  await resume.locator("button.primary:visible").click();
  await expect(resume.locator("h2")).toContainText("3 / 3");
  expect(keys).toEqual(JSON.parse(stored!).slots.map((slot:{key:string})=>slot.key));
  expect(options).toContain('"languages":"eng"');
  expect(options).toContain('"schema":{"template":"vat_invoice"}');
  await refresh();
  await expect(resume.locator(".batch-open")).toHaveAttribute("href","#/jobs/batch/"+batch);
  await expect(resume.locator(".batch-review-open")).toHaveAttribute("href",new RegExp(batch));
  await expect(resume.locator("tbody .batch-progress")).toHaveCount(3);
  const jobs=await api<{jobs:unknown[]}>(s.keys.operator,"GET","/api/v1/jobs?batch_id="+batch);
  expect(jobs.jobs).toHaveLength(3);
  await resume.locator(".page-heading button").click();
  await expect(page.locator("#up-file")).toBeAttached();
  expect(await page.evaluate(()=>Object.keys(sessionStorage).some(k=>k.startsWith("omniocr.upload.")))).toBe(false);
});

test("a retry after changing settings finds the original receipt even if session storage is disabled",async({page})=>{
  const s=state();
  await login(page,s.keys.operator);
  await page.evaluate(()=>{
    const write=Storage.prototype.setItem;
    Storage.prototype.setItem=function(key,value){
      if(key.startsWith("omniocr.upload.")) throw new DOMException("blocked","SecurityError");
      return write.call(this,key,value);
    };
  });
  await page.locator("nav a",{hasText:"Import"}).click();
  let submissions=0;
  let job="";
  await page.route(url=>url.pathname==="/api/v1/jobs",async route=>{
    if(route.request().method()!=="POST") return route.continue();
    submissions++;
    const response=await route.fetch();
    expect(response.status()).toBe(202);
    job=(await response.json()).job_id;
    return route.fulfill({status:503,json:{code:"SERVER_DISCONNECTED"}});
  });
  await page.locator("#up-file").setInputFiles({name:"source.pdf",mimeType:"application/pdf",buffer:readFileSync(s.files.hybrid)});
  await page.getByRole("button",{name:"Submit",exact:true}).click();
  const row=page.getByTestId("upload-queue").locator("tbody tr");
  await expect(row).toContainText("SERVER_DISCONNECTED");
  await expect(page.locator(".upload-page")).toContainText("Could not save all resume details");
  await page.locator("#up-language").selectOption("eng");
  await row.getByRole("button",{name:"Retry",exact:true}).click();
  await expect(row.locator("code.mono")).toHaveText(job);
  await expect(row).toContainText("Automatic language");
  expect(submissions).toBe(1);
});

test("late receipt between matching and confirmation skips that pending upload",async({page},info)=>{
  const s=state();
  await login(page,s.keys.operator);
  await page.locator("nav a",{hasText:"Import"}).click();
  const files=[s.files.invoice_gap,s.files.contract_gap].map((path,i)=>({
    name:i?"contract-gap.pdf":"invoice-gap.pdf",mimeType:"application/pdf",buffer:readFileSync(path)
  }));
  const submitted:string[]=[];
  await page.route(url=>url.pathname==="/api/v1/jobs",async route=>{
    if(route.request().method()!=="POST") return route.continue();
    submitted.push(route.request().headers()["idempotency-key"]!);
    if(submitted.length===1) return route.fulfill({status:503,json:{code:"TIMEOUT"}});
    return route.continue();
  });
  await page.locator("#up-file").setInputFiles(files);
  await page.locator("#up-exact").check();
  await page.locator("#up-language").selectOption("chi_sim");
  await page.getByRole("button",{name:"Submit",exact:true}).click();
  await expect(page.getByTestId("upload-queue")).toContainText("TIMEOUT");
  const saved=await page.evaluate(()=>JSON.parse(Object.entries(sessionStorage).find(([k])=>k.startsWith("omniocr.upload."))![1]));
  await page.reload();
  await page.locator("#api-key").fill(s.keys.operator);
  await page.locator("form button[type=submit]").click();
  const resume=page.getByTestId("resume");
  await expect(resume.locator("h2")).toHaveText("Submitted 0 of 2 files");
  await page.locator("#resume-files").setInputFiles(files);
  await expect(resume.locator("button.primary:visible")).toHaveText("Send remaining (2)");
  const late=await page.request.post(s.base+"/api/v1/jobs",{
    headers:{Authorization:"Bearer "+s.keys.operator,"Idempotency-Key":submitted[0]!},
    multipart:{file:files[0]!,batch_key:saved.batchKey,options:JSON.stringify(saved.slots[0].settings)}
  });
  expect(late.status()).toBe(202);
  await resume.locator("button.primary:visible").click();
  await expect(resume.locator("h2")).toHaveText("Submitted 2 of 2 files");
  expect(submitted).toEqual(saved.slots.map((slot:{key:string})=>slot.key));
  await expect(resume.locator(".batch-progress")).toHaveCount(2);
  await page.getByRole("button",{name:"中文"}).click();
  await expect(resume.locator("tbody")).toContainText("简体中文");
  await page.screenshot({path:info.outputPath("late.png")});
});

test("a removed slot cannot be submitted again after the first response is lost",async({page})=>{
  const s=state();
  await login(page,s.keys.operator);
  await page.locator("nav a",{hasText:"Import"}).click();
  await page.locator("#up-file").setInputFiles(s.files.invoice);
  let submissions=0;
  await page.route(url=>url.pathname==="/api/v1/jobs",async route=>{
    if(route.request().method()!=="POST")return route.continue();
    submissions++;
    return route.fulfill({status:503,json:{code:"RESPONSE_LOST"}});
  });
  await page.getByRole("button",{name:"Submit",exact:true}).click();
  const row=page.getByTestId("upload-queue").locator("tbody tr");
  await expect(row).toContainText("RESPONSE_LOST");
  await page.route("**/api/v1/batches/resolve-uploads",async route=>{
    const response=await route.fetch();
    const receipt=await response.json();
    await route.fulfill({response,json:{...receipt,removed:[0]}});
  });
  await row.getByRole("button",{name:"Retry",exact:true}).click();
  await expect(row).toContainText("Deleted · skipped");
  await expect(row.getByRole("button",{name:"Retry",exact:true})).toHaveCount(0);
  await expect(page.locator(".upload-submit button")).toBeDisabled();
  expect(submissions).toBe(1);
});
