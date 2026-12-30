import { randomUUID } from "node:crypto";
import { resolve } from "node:path";
import { expect, test } from "@playwright/test";
import { api, login, state, uploadJob, waitJob } from "./helpers";

test("resume after another window supersedes one job and a second receipt is lost", async ({page},testInfo)=>{
  const s = state();
  const key = s.keys.operator;
  const batch = randomUUID();
  const cancelled = [];
  for (const file of [s.files.contract_long,s.files.contract,s.files.table]) {
    const id = await uploadJob(key,file,undefined,batch);
    await api(key,"POST","/api/v1/jobs/"+id+"/cancel");
    expect(await waitJob(key,id)).toBe("cancelled");
    cancelled.push(id);
  }
  const intact = await uploadJob(key,s.files.invoice,undefined,batch);
  expect(await waitJob(key,intact)).toBe("succeeded");
  const list = await api<{jobs:{batch_id:string}[]}>(key,"GET","/api/v1/jobs?job_id="+intact);
  const group = list.jobs[0]!.batch_id;
  await login(page,key);
  await page.goto(s.base+"/app/#/jobs/batch/"+group);
  const recovery = page.locator(".batch-recovery");
  await expect(recovery.getByRole("checkbox")).toHaveCount(3);
  for (const checkbox of await recovery.getByRole("checkbox").all()) await checkbox.check();
  const calls: {source:string;key:string;child?:string;status:number}[] = [];
  await page.route("**/api/v1/jobs/*/rerun",async route=>{
    const req = route.request();
    expect(req.postDataJSON()).toEqual({recovery_batch:group});
    const source = new URL(req.url()).pathname.split("/").at(-2)!;
    if (!calls.length) await api(key,"POST","/api/v1/jobs/"+source+"/rerun");
    const response = await route.fetch();
    calls.push({source,key:req.headers()["idempotency-key"]!,child:(await response.json()).job_id,status:response.status()});
    if (calls.length===2) await route.abort("failed");
    else await route.fulfill({response});
  });
  const confirm = () => page.getByRole("dialog").getByRole("button",{name:"Confirm"}).click();
  await recovery.getByRole("button",{name:"Rerun selected (3)"}).click();
  await confirm();
  const report = page.locator(".recovery-report");
  const states = () => report.locator(".receipt-item").evaluateAll(rows=>rows.map(r=>r.getAttribute("data-state")));
  await expect.poll(states).toEqual(["changed","unknown","paused"]);
  expect(calls.map(c=>c.status)).toEqual([409,202]);
  await page.getByRole("button",{name:"中文"}).click();
  await expect(report).toContainText("回执待核对");
  await report.evaluate(el=>el.scrollIntoView({block:"center"}));
  await page.screenshot({path:resolve(testInfo.outputDir,"pending.png")});
  await page.getByRole("button",{name:"English"}).click();
  await report.getByRole("button",{name:"Continue (2)"}).click();
  await confirm();
  await expect.poll(states).toEqual(["changed","replayed","accepted"]);
  expect(calls.map(c=>c.status)).toEqual([409,202,200,202]);
  expect(calls[2]).toEqual({...calls[1],status:200});
  expect([...new Set(calls.map(c=>c.source))].sort()).toEqual(cancelled.sort());
  for(const call of calls.slice(2)) {
    expect(await waitJob(key,call.child!)).toBe("succeeded");
    await expect(report.locator('a[href*="'+call.child+'"]')).toHaveCount(1);
  }
  const history = await api<{jobs:{job_id:string}[]}>(key,"GET","/api/v1/jobs?batch_history=true&batch_id="+group);
  expect(history.jobs).toHaveLength(7);
  expect(history.jobs.some(job=>job.job_id===intact)).toBe(true);
  await report.locator('[data-state=replayed] a').last().click();
  await expect(page).toHaveURL(new RegExp(calls[2]!.child+".*timeline"));
});

test("upload queue picks up a different window's result and honours stop during acknowledgement",async ({page})=>{
  const s=state(), key=s.keys.operator;
  await login(page,key);
  await page.locator("nav a",{hasText:"Import"}).click();
  // Let Chromium send the multipart file directly. Only intercept JSON rerun requests.
  page.on("response",async response=>{
    if (new URL(response.url()).pathname!=="/api/v1/jobs" || response.request().method()!=="POST") return;
    expect(response.status()).toBe(202);
    await api(key,"POST","/api/v1/jobs/"+(await response.json()).job_id+"/cancel");
  });
  let release!:()=>void;
  const wait=new Promise<void>(resolve=>{release=resolve;});
  const calls: string[]=[];
  let first = "";
  await page.route("**/api/v1/jobs/*/rerun",async route=>{
    calls.push(route.request().url());
    if (calls.length===1) {
      const resp=await api<{job_id:string}>(key,"POST",new URL(calls[0]!).pathname);
      first=resp.job_id;
    }
    const response=await route.fetch();
    if (calls.length===2) await wait;
    await route.fulfill({response});
  });
  await page.locator("#up-file").setInputFiles([s.files.contract,s.files.invoice,s.files.contract_long]);
  await page.getByRole("button",{name:"Submit",exact:true}).click();
  const queue=page.getByTestId("upload-queue");
  const recovery=queue.locator(".batch-recovery");
  await expect(recovery.getByRole("checkbox")).toHaveCount(3);
  for (const box of await recovery.getByRole("checkbox").all()) await box.check();
  await recovery.getByRole("button",{name:"Rerun selected (3)"}).click();
  await page.getByRole("dialog").getByRole("button",{name:"Confirm"}).click();
  await expect.poll(()=>calls.length).toBe(2);
  await recovery.getByRole("button",{name:"Stop remaining submissions"}).click();
  release();
  await expect(queue.locator("tbody .status[data-value=succeeded]")).toHaveCount(2);
  await expect(queue.locator("code.mono").first()).toHaveText(first);
  await expect(recovery.getByRole("checkbox")).toHaveCount(1);
  await expect(recovery).toContainText("contract_long.pdf");
  await expect(queue.locator(".recovery-history")).toHaveCount(1);
  expect(calls).toHaveLength(2);
});
