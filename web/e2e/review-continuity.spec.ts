import { randomUUID } from "node:crypto";
import { expect, test } from "@playwright/test";
import { login, state, uploadJob, waitJob } from "./helpers";

test("superseded review opens only the verified successor without its old receipt or draft", async ({page}, info) => {
  page.setDefaultTimeout(9000);
  const s=state();
  const {operator,reviewer}=s.keys;
  const job=await uploadJob(operator,s.files.contract_conflict,{schema:{template:"purchase_contract"}});
  expect(await waitJob(operator,job)).toBe("succeeded");
  await login(page,reviewer);
  await page.goto(s.base+"/app/#/jobs/"+job+"/reviews");
  await page.getByRole("button",{name:"amount",exact:true}).click();
  const panel=page.locator('.review-panel[aria-label="field:amount"]');
  const load=panel.getByRole("button",{name:"Load evidence"});
  await load.click();
  const draft=panel.locator('input[id^="rv-value-"]');
  await draft.fill("42000.00");
  const correct=panel.getByRole("button",{name:"Correct",exact:true});
  await expect(correct).toBeEnabled();
  const rerun=await page.request.post(s.base+"/api/v1/jobs/"+job+"/rerun",{
    headers:{Authorization:"Bearer "+operator,"Idempotency-Key":randomUUID()},
  });
  expect(rerun.status()).toBe(202);
  const next=(await rerun.json()).job_id;
  expect(await waitJob(operator,next)).toBe("succeeded");
  const bounced=page.waitForResponse(r=>r.url().endsWith("/decisions"));
  await correct.click();
  expect((await bounced).status()).toBe(409);
  const notice=panel.locator(".review-superseded");
  await expect(notice).toContainText("Revision 1 → 2");
  await expect(correct).toHaveCount(0);
  await notice.locator("summary").click();
  await expect(notice.locator("bdi")).toHaveText("42000.00");
  await page.getByRole("button",{name:"中文"}).click();
  await notice.evaluate(el=>el.scrollIntoView({block:"center"}));
  await expect(notice).toContainText("审核新版同一字段");
  await page.screenshot({path:info.outputPath("review.png")});
  const link=notice.getByRole("link");
  const target=await link.getAttribute("href");
  expect(target).toMatch(new RegExp("^#/jobs/"+next+"/reviews/rvw_[a-z0-9]{26}$"));
  await link.click();
  await expect(draft).toHaveValue("");
  await expect(draft).toHaveAttribute("id","rv-value-"+target!.split("/").at(-1));
  await page.getByRole("button",{name:"English"}).click();
  await expect(panel.getByRole("button",{name:"Reject",exact:true})).toBeDisabled();
  await load.click();
  await expect(panel.getByRole("button",{name:"Reject",exact:true})).toBeEnabled();
  await page.locator(".review-scope a").click();
  await expect(page.locator(".review-scope")).toHaveCount(0);
  await expect(page.getByRole("button",{name:"amount",exact:true})).toBeVisible();
});

test("a claimed review superseded before evidence lookup clears the old pending list",async ({page},info)=>{
  const s=state();
  const {operator,reviewer}=s.keys;
  const job=await uploadJob(operator,s.files.invoice,{schema:{template:"vat_invoice"}});
  expect(await waitJob(operator,job)).toBe("succeeded");
  await login(page,reviewer);
  await page.goto(s.base+"/app/#/jobs/"+job+"/reviews");
  await page.getByRole("button",{name:"total",exact:true}).click();
  const panel=page.locator('.review-panel[aria-label="field:total"]');
  await panel.getByRole("button",{name:"Claim",exact:true}).click();
  await expect(panel.getByRole("button",{name:/Release/})).toBeVisible();
  const result=await page.request.post(s.base+"/api/v1/jobs/"+job+"/rerun",{
    headers:{Authorization:"Bearer "+operator,"Idempotency-Key":randomUUID()},
  });
  expect(result.status()).toBe(202);
  expect(await waitJob(operator,(await result.json()).job_id)).toBe("succeeded");
  await panel.getByRole("button",{name:"Load evidence"}).click();
  const notice=panel.locator(".review-superseded");
  await expect(notice).toBeVisible();
  await expect(page.getByRole("button",{name:"invoice_no",exact:true})).toHaveCount(0);
  await expect(page.getByRole("button",{name:"total",exact:true})).toHaveCount(0);
  await expect(panel.getByRole("button",{name:/Claim|Release|Accept|Correct|Reject/})).toHaveCount(0);
  await page.getByRole("button",{name:"中文"}).click();
  await expect(notice).toContainText("版本 1 → 2");
  await page.screenshot({path:info.outputPath("claimed.png")});
});

test("open the exact historical field from the stale inbox after a fresh login",async ({page},info)=>{
  const s=state();
  const {operator,reviewer}=s.keys;
  const job=await uploadJob(operator,s.files.contract,{schema:{template:"purchase_contract"}});
  expect(await waitJob(operator,job)).toBe("succeeded");
  const rerun=await page.request.post(s.base+"/api/v1/jobs/"+job+"/rerun",{
    headers:{Authorization:"Bearer "+operator,"Idempotency-Key":randomUUID()},
  });
  expect(rerun.status()).toBe(202);
  const next=(await rerun.json()).job_id;
  expect(await waitJob(operator,next)).toBe("succeeded");
  await login(page,reviewer);
  await page.goto(s.base+"/app/#/reviews");
  await page.locator("#rv-status").selectOption("stale");
  const row=page.locator("tr").filter({has:page.getByRole("button",{name:"contract_no",exact:true})})
    .filter({has:page.getByRole("link",{name:job,exact:true})});
  await row.getByRole("link").click();
  const panel=page.locator('.review-panel[aria-label="field:contract_no"]');
  await expect(panel.locator(".review-superseded")).toContainText("Revision 1 → 2");
  await expect(panel.locator("input")).toHaveCount(0);
  await page.getByRole("button",{name:"中文"}).click();
  await expect(page.locator(".review-scope")).toContainText("已定位到指定审核项");
  await page.screenshot({path:info.outputPath("history.png")});
  await panel.locator(".review-superseded a").click();
  await expect(page).toHaveURL(new RegExp("/jobs/"+next+"/reviews/rvw_"));
  await expect(panel.locator('input[id^="rv-value-"]')).toHaveValue("");
});

test("after a template switch, reference the new document without guessing a matching field",async ({page},info)=>{
  const s=state();
  const {operator,reviewer}=s.keys;
  const job=await uploadJob(operator,s.files.invoice,{auto_template:true});
  expect(await waitJob(operator,job)).toBe("succeeded");
  const rerun=await page.request.post(s.base+"/api/v1/jobs/"+job+"/rerun?template=purchase_receipt",{
    headers:{Authorization:"Bearer "+operator,"Idempotency-Key":randomUUID()},
  });
  expect(rerun.status()).toBe(202);
  const next=(await rerun.json()).job_id;
  expect(["partial","succeeded"]).toContain(await waitJob(operator,next));
  await login(page,reviewer);
  await page.goto(s.base+"/app/#/jobs/"+job+"/reviews");
  await page.getByRole("checkbox",{name:/pending/i}).uncheck();
  await page.getByRole("button",{name:"total",exact:true}).click();
  const link=page.locator(".review-superseded a");
  await expect(link).toHaveText(/Open latest document/);
  await expect(link).toHaveAttribute("href","#/jobs/"+next);
  await page.getByRole("button",{name:"中文"}).click();
  await expect(link).toContainText("查看最新文档");
  await page.screenshot({path:info.outputPath("template.png")});
  await link.click();
  await expect(page).toHaveURL(s.base+"/app/#/jobs/"+next);
  await expect(page.locator(".review-panel")).toHaveCount(0);
});
