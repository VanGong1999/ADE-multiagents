import {expect,test} from "@playwright/test";
import type {JobDetail} from "../src/api/types";
import {api,login,state,uploadJob,waitJob} from "./helpers";

test("resume a long job across snapshot loss, token outage and expired event cursor",async({page},info)=>{
  const s=state();
  const id=await uploadJob(s.keys.operator,s.files.invoice,{schema:{template:"vat_invoice"}});
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  await login(page,s.keys.operator);
  const path="/api/v1/jobs/"+id;
  const complete=await api<JobDetail>(s.keys.operator,"GET",path);
  let snapshots=0,tokens=0,writes=0;
  const cursors:string[]=[];
  const unavailable={status:503,json:{code:"DATABASE_UNAVAILABLE",retryable:true,details:{retry_after_s:2}}};
  page.on("request",req=>{
    if(req.method()==="POST" && new URL(req.url()).pathname==="/api/v1/jobs") writes++;
  });
  await page.route("**"+path,async r=>{
    snapshots++;
    if(snapshots===2) return r.fulfill(unavailable);
    if(snapshots>=5) return r.fulfill({json:complete});
    return r.fulfill({json:{...complete,status:"running",result_revision:null,
      last_event_id:complete.last_event_id-5+snapshots}});
  });
  await page.route("**"+path+"/events/token",async r=>{
    tokens++;
    if(tokens===1)return r.fulfill(unavailable);
    return r.continue();
  });
  await page.route("**"+path+"/events?*",async r=>{
    cursors.push(new URL(r.request().url()).searchParams.get("after_seq")??"missing");
    if(cursors.length===1) return r.fulfill({status:410,json:{code:"EVENT_CURSOR_EXPIRED"}});
    return r.continue();
  });
  await page.goto(s.base+"/app/#/jobs/"+id+"/timeline");
  const banner=page.locator(".stream-recovery");
  await expect(banner).toContainText("Restoring job progress");
  await page.getByRole("button",{name:"中文"}).click();
  await expect(banner).toContainText("第 2 次重连");
  await page.screenshot({path:info.outputPath("reconnect.png")});
  await expect(page.locator('.wb-head .status[data-value="succeeded"]')).toBeVisible();
  await expect(banner).toHaveCount(0);
  expect(cursors).toEqual([String(complete.last_event_id-2),String(complete.last_event_id-1)]);
  expect(writes).toBe(0);
  expect(tokens).toBe(3);
});

test("stop on forbidden snapshot and allow explicit read recovery",async({page})=>{
  const s=state();
  const id=await uploadJob(s.keys.operator,s.files.contract_long,{schema:{template:"purchase_contract"}});
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  await login(page,s.keys.operator);
  let reads=0;
  await page.route("**/api/v1/jobs/"+id,async r=>{
    if(++reads===1)return r.fulfill({status:403,json:{code:"FORBIDDEN",retryable:false}});
    return r.continue();
  });
  await page.goto(s.base+"/app/#/jobs/"+id);
  const error=page.getByRole("alert").filter({hasText:"FORBIDDEN"});
  await expect(error).toBeVisible();
  await expect(page.locator(".stream-recovery")).toHaveCount(0);
  await error.getByRole("button",{name:"Retry"}).click();
  await expect(page.locator('.wb-head .status[data-value="succeeded"]')).toBeVisible();
  expect(reads).toBe(2);
});

test("restore a failed trace with an unchanged event ID and no new business mutation",async({page})=>{
  const s=state();
  const id=await uploadJob(s.keys.operator,s.files.hybrid,{schema:{template:"purchase_contract"}});
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  await login(page,s.keys.operator);
  const path="/api/v1/jobs/"+id;
  const final=await api<JobDetail>(s.keys.operator,"GET",path);
  let reads=0,traces=0,attempts=0;
  await page.route("**"+path,async route=>{
    if(++reads===1)return route.fulfill({status:503,json:{code:"DATABASE_UNAVAILABLE"}});
    return route.fulfill({json:reads<4 ? {...final,status:"running",result_revision:null} : final});
  });
  await page.route("**"+path+"/trace",async route=>{
    if(++traces===1)return route.fulfill({status:503,json:{code:"DATABASE_UNAVAILABLE"}});
    return route.continue();
  });
  await page.route("**"+path+"/events/token",async route=>{
    attempts++;
    return route.fulfill({status:503,json:{code:"DATABASE_UNAVAILABLE",details:{retry_after_s:2}}});
  });
  await page.goto(s.base+"/app/#/jobs/"+id+"/timeline");
  await expect(page.locator(".stream-recovery")).toBeVisible();
  await expect(page.getByRole("alert").filter({hasText:"DATABASE_UNAVAILABLE"})).toBeVisible();
  await expect(page.locator(".wb-head .status[data-value=running]")).toBeVisible();
  await expect.poll(()=>traces).toBeGreaterThanOrEqual(2);
  await expect(page.locator(".wb-head .status[data-value=succeeded]")).toBeVisible();
  await expect(page.getByRole("alert").filter({hasText:"DATABASE_UNAVAILABLE"})).toHaveCount(0);
  expect(attempts).toBe(2);
});
