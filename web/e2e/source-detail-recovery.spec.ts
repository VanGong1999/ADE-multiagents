import {test,expect} from "@playwright/test";
import {login,state,uploadJob,waitJob} from "./helpers";

test("ADE retries the same failed review detail, aborts on return, and keeps the next selection",async({page})=>{
  const s=state();
  const id=await uploadJob(s.keys.operator,s.files.hybrid_multi,{native_text:"auto",engines:["FIXTURE"],repair:"off"});
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  await login(page,s.keys.reviewer);
  await page.goto(s.base+"/app/#/jobs/"+id+"/timeline");
  const queue=page.locator(".source-queue");
  const open=page.locator(".agent-flow").getByRole("button",{name:"Review OCR conflicts on page 1",exact:true});
  const detail=/\/api\/v1\/reviews\/[^/?]+$/;
  const reads:string[]=[];
  let release!:()=>void;
  const barrier=new Promise<void>(resolve=>{release=resolve;});
  await page.route(detail,async route=>{
    reads.push(route.request().url());
    if (reads.length===1) return route.abort("failed");
    if (reads.length===2) await barrier;
    await route.continue();
  });
  await open.click();
  const retry=queue.getByRole("button",{name:"Retry",exact:true});
  await expect(retry).toBeVisible();
  const failed=page.waitForEvent("requestfailed",r=>detail.test(r.url()));
  await retry.click();
  await expect.poll(()=>reads.length).toBe(2);
  expect(reads[1]).toBe(reads[0]);
  await queue.getByRole("button",{name:"Back to ADE flow"}).click();
  release();
  expect((await failed).url()).toEqual(reads[0]);
  await expect(open).toBeFocused();
  await open.click();
  await queue.getByRole("button",{name:"Load evidence"}).click();
  await expect(queue.locator("li[data-current=true]")).toBeVisible();
  await expect(queue.getByRole("alert")).toHaveCount(0);
  expect(reads).toEqual(Array(3).fill(reads[0]));
});
