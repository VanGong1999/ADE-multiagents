import {test,expect} from "@playwright/test";
import {api, login, state, uploadJob, waitJob} from "./helpers";

test("open the exact non-anchor OCR difference from ADE, retain the comparison and separate the group",async ({page},info)=>{
  const s=state();
  const id=await uploadJob(s.keys.operator,s.files.hybrid_multi,{native_text:"auto",engines:["FIXTURE"],repair:"off"});
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  await login(page,s.keys.reviewer);
  await page.goto(s.base+"/app/#/jobs/"+id+"/timeline");
  const queue=page.locator(".source-queue");
  const team=page.locator(".agent-flow");
  await team.locator('.page-compare [data-kind=numbers]').first().click();
  const comparison=page.locator(".process-stages .line-readings");
  await comparison.getByRole("searchbox").fill("18,600");
  const row=comparison.locator("article").filter({hasText:"18,600"}).filter({has:page.locator(".review-line-link")});
  const open=row.getByRole("button",{name:"Review this line"});
  await expect(open).toHaveCount(1);
  await page.getByRole("button",{name:"中文"}).click();
  await row.evaluate(el=>el.scrollIntoView({block:"center"}));
  await page.screenshot({path:info.outputPath("compare.png")});
  await page.getByRole("button",{name:"English"}).click();
  const query=page.waitForRequest(r=>r.url().includes("/api/v1/reviews?") && r.url().includes("source_anchor="));
  await open.click();
  const params=new URL((await query).url()).searchParams;
  expect(params.get("source_page")).toBe("0");
  expect(params.get("job_id")).toBe(id);
  expect(params.get("revision")).toBe("1");
  await queue.getByRole("button",{name:"Load evidence"}).click();
  const selected=queue.locator(".hits li[data-current=true]");
  await expect(selected).toContainText("18,600.00");
  await expect(queue.locator(".hits li:visible")).toHaveCount(3);
  await expect(queue.getByRole("button",{name:"Previous difference"})).toBeEnabled();
  await expect(queue.getByRole("button",{name:"Next difference"})).toBeEnabled();
  await expect(page.locator("polygon[data-evidence]").first()).toBeInViewport();
  await page.getByRole("button",{name:"中文"}).click();
  await selected.evaluate(el=>el.scrollIntoView({block:"center"}));
  await page.screenshot({path:info.outputPath("linked.png")});
  await page.getByRole("button",{name:"English"}).click();
  await queue.getByRole("button",{name:"Back to ADE flow"}).click();
  await expect(open).toBeFocused();
  await expect(comparison.getByRole("searchbox")).toHaveValue("18,600");
  const all=await api<{reviews:{status:string}[]}>(s.keys.reviewer,"GET","/api/v1/reviews?status=all&source_page=0&job_id="+id+"&revision=1");
  expect(all.reviews.map(r=>r.status)).toEqual(["open"]);
});

test("operator inspects page evidence and passes an item link to an independent reviewer",async ({page,browser})=>{
  const s=state();
  const id=await uploadJob(s.keys.operator,s.files.hybrid,{native_text:"auto",engines:["FIXTURE"],repair:"off"});
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  await login(page,s.keys.operator);
  await page.goto(s.base+"/app/#/jobs/"+id+"/timeline");
  await page.getByRole("button",{name:"Review OCR conflicts on page 1"}).click();
  const queue=page.locator(".source-queue");
  await queue.getByRole("button",{name:"Load evidence"}).click();
  await expect(queue.locator(".review-alternative").first()).toBeVisible();
  await expect(queue.getByRole("button",{name:"Accept",exact:true})).toHaveCount(0);
  const url=await queue.locator(".review-group-link").getAttribute("href");
  expect(url).toContain("/jobs/"+id+"/reviews/");
  const other=await browser.newPage();
  try {
    await login(other,s.keys.reviewer);
    await other.goto(s.base+"/app/"+url);
    const panel=other.locator(".review-panel");
    await expect(panel.getByRole("button",{name:"Accept",exact:true})).toBeDisabled();
    await panel.getByRole("button",{name:"Load evidence"}).click();
    await expect(panel.getByRole("button",{name:"Accept",exact:true})).toBeEnabled();
    const focused=panel.locator(".hits li[data-current=true]");
    await expect(focused.locator(".review-alternative")).toHaveCount(2);
    await expect(focused).toContainText("654,159.32");
    await expect(focused).toContainText("18,600.00");
  } finally {await other.close();}
});

test("a missing peer in an otherwise complete receipt cannot enable an ADE decision",async ({page})=>{
  const s=state();
  const id=await uploadJob(s.keys.operator,s.files.hybrid_multi,{native_text:"verify",engines:["FIXTURE"],repair:"off"});
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  await login(page,s.keys.reviewer);
  await page.goto(s.base+"/app/#/jobs/"+id+"/timeline");
  await page.locator('.page-compare [data-kind=numbers]').first().click();
  await page.locator(".process-stages .line-readings").getByRole("searchbox").fill("2023-09-17");
  await page.getByRole("button",{name:"Review this line"}).click();
  const queue=page.locator(".source-queue");
  await page.route("**/evidence/query", async route=>{
    const response=await route.fetch();
    const receipt=await response.json();
    expect(receipt.coverage.complete).toBe(true);
    const peers=receipt.hits.filter((h:{review_required:boolean})=>h.review_required);
    expect(peers.length).toBe(3);
    receipt.hits=receipt.hits.filter((hit:{atom_id:string})=>hit.atom_id!==peers[1].atom_id);
    await route.fulfill({response,json:receipt});
  },{times:1});
  const load=queue.getByRole("button",{name:"Load evidence"});
  const accept=queue.getByRole("button",{name:"Accept",exact:true});
  await load.click();
  await expect(queue.getByRole("alert")).toContainText("Could not verify");
  await expect(accept).toBeDisabled();
  await expect(queue.locator(".hits")).toHaveCount(0);
  await load.click();
  await expect(accept).toBeEnabled();
  await expect(queue.locator(".hits li[data-current=true]")).toContainText("2023-09-17");
  await expect(queue.getByRole("alert")).toHaveCount(0);
});

test("an ADE page decision closes its group and preserves the extracted revision and comparison",async ({page})=>{
  const s=state();
  const id=await uploadJob(s.keys.operator,s.files.hybrid_multi,
    {engines:["FIXTURE"],native_text:"verify",repair:"off",schema:{template:"purchase_contract"}});
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  const source=()=>api<{revision_sha256:string;revision:number;document:{candidates:unknown[]};fields:unknown[]}>(
    s.keys.operator,"GET","/api/v1/jobs/"+id+"/result?view=extracted");
  const before=await source();
  expect(before.fields.length).toBeGreaterThan(0);
  await login(page,s.keys.reviewer);
  await page.goto(s.base+"/app/#/jobs/"+id+"/timeline");
  const link=page.getByRole("button",{name:"Review OCR conflicts on page 1"});
  await link.click();
  const queue=page.locator(".source-queue");
  const panel=queue.locator(".review-panel");
  await panel.getByRole("button",{name:"Load evidence"}).click();
  await expect(panel.locator(".hits li:visible")).toHaveCount(3);
  await panel.getByRole("button",{name:"Next difference"}).click();
  await panel.getByRole("button",{name:"Next difference"}).click();
  await panel.getByRole("button",{name:"Reject",exact:true}).click();
  await expect(panel.getByRole("status").filter({hasText:"Decision recorded"})).toBeVisible();
  const pending=await api<{reviews:unknown[]}>(s.keys.reviewer,"GET",
    "/api/v1/reviews?status=pending&source_page=0&job_id="+id+"&revision="+before.revision);
  expect(pending.reviews).toHaveLength(0);
  const after=await source();
  expect(after.revision_sha256).toBe(before.revision_sha256);
  expect(after.document.candidates).toEqual(before.document.candidates);
  expect(after.fields).toEqual(before.fields);
  await queue.getByRole("button",{name:"Back to ADE flow"}).click();
  await expect(link).toBeFocused();
  await link.click();
  await expect(panel).toBeVisible();
  await expect(panel.getByRole("button",{name:"Load evidence"})).toHaveCount(0);
  await expect(panel.getByRole("button",{name:"Reject",exact:true})).toHaveCount(0);
});
