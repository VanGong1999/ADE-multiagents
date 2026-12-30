import { expect, test } from "@playwright/test";
import { api, login, state, uploadJob, waitJob } from "./helpers";

test("first-pass categories link a batch to original page numbers without counting a page twice", async ({page},info)=>{
  const s=state(), key=s.keys.operator, group="first-read-navigation-250";
  const job=await uploadJob(key,s.files.contract_long,{native_text:"auto"},group);
  const other=await uploadJob(key,s.files.contract,{native_text:"auto"},group);
  for (const id of [job,other]) expect(await waitJob(key,id)).toBe("succeeded");
  const {batch_id}=await api<{batch_id:string}>(key,"GET","/api/v1/jobs/"+job);
  await login(page,key);
  // Preserve the server's physical pages, job state and images. Simulate mixed engine receipts.
  await page.route("**/api/v1/jobs?**",async route=>{
    const response=await route.fetch(), body=await response.json();
    for(const row of body.jobs){
      if(row.job_id===job) row.progress.first_read={
        pages:6,dual_ocr_pages:0,engine_pages:{E04:4},failure_pages:{timeout:1},
        issues:{affected:3,failed:1,empty:1,unread:2},
      };
      if(row.job_id===other) delete row.progress.first_read;
    }
    await route.fulfill({response,json:body});
  });
  await page.route("**/api/v1/jobs/"+job+"/trace",async route=>{
    const response=await route.fetch(), body=await response.json();
    const node=body.nodes.find((n:{node_id:string})=>n.node_id==="recognize");
    node.first_read_pages=Array.from({length:6},(_,i)=>({
      page_index:i,dual:false,readings:[2,4].includes(i)?[]:["E04"],
      failed:i===1?["E09"]:[],failure_reasons:i===1?{E09:"timeout"}:undefined,empty:i===2?["E04"]:[],
    }));
    await route.fulfill({response,json:body});
  });
  await page.goto(s.base+"/app/#/jobs/batch/"+batch_id);
  const matrix=page.locator(".batch-steps");
  await expect(matrix.locator("tbody tr")).toHaveCount(2);
  await expect(matrix.locator("[data-read=affected]")).toHaveText("Affected pages · 3");
  await matrix.locator("[data-read=timeout]").click();
  await expect(matrix.locator("a.first-read")).toHaveAttribute("href",new RegExp(job+"/timeline/recognize/1/timeout$"));
  await expect(matrix.locator("tbody tr")).toHaveCount(1);
  await matrix.locator("a.first-read").click();
  await expect(page.locator(".first-pages [data-read=timeout]")).toHaveAttribute("aria-pressed","true");
  await expect(page.locator(".first-page")).toHaveCount(1);
  await expect(page.locator(".first-page")).toContainText("Page 2");
  await expect(page.locator(".first-failure")).toContainText("Check later attempts");
  await page.goto(s.base+"/app/#/jobs/batch/"+batch_id);
  await matrix.locator("[data-read=unread]").click();
  await expect(matrix.locator("tbody tr")).toHaveCount(1);
  await expect(matrix.locator(".batch-read-issues")).toContainText("Showing 1/2 files · 1 with first-pass records");
  const link=matrix.locator("a.first-read");
  await expect(link).toHaveAttribute("href",new RegExp(job+"/timeline/recognize/1/unread$"));
  await link.click();
  const panel=page.locator(".first-pages"), rows=panel.locator(".first-page");
  await expect(rows).toHaveCount(2);
  await expect(rows.first()).toContainText("Page 3");
  await rows.last().locator("button").click();
  await expect(page.locator(".wb-canvas img")).toHaveAttribute("alt","Page 5");
  await panel.locator("[data-read=failed]").click();
  await expect(rows).toHaveCount(1);
  await expect(rows).toContainText("Timeout · Tesseract");
  await page.getByRole("button",{name:"中文"}).click();
  await panel.locator("[data-read=timeout]").click();
  await expect(rows).toHaveCount(1);
  await expect(rows.locator(".first-failure")).toContainText("识别超时 · Tesseract");
  await expect(rows.locator(".first-failure")).toContainText("先查看后续重试结果");
  await expect(rows).toContainText("PP-OCRv5 Mobile");
  await rows.locator("button").click();
  await expect(page.locator(".wb-canvas img")).toHaveAttribute("alt","第 2 页");
  await panel.scrollIntoViewIfNeeded();
  await page.screenshot({path:info.outputPath("failure.png")});
  await panel.locator("[data-read=empty]").click();
  await expect(rows).toHaveCount(1);
  await expect(rows).toContainText("返回空结果 · PP-OCRv5 Mobile");
  await panel.getByRole("button",{name:"清除首读筛选"}).click();
  await expect(rows).toHaveCount(6);
});
