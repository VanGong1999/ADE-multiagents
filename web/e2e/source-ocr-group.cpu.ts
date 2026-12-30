import {expect,test} from "@playwright/test";
import {api,login,state,uploadJob,waitJob} from "./helpers";
import type {JobResult, ReviewRow} from "../src/api/types";

test("local dual OCR opens a committed evidence group without losing the selected page",async ({page},info)=>{
  test.skip(!process.env.OMNIOCR_E2E_PPV5,"Local PP-OCRv5 models required");
  const s=state(), key=s.keys.operator;
  const job=await uploadJob(key,s.files.continued_invoice!,{
    native_text:"off",engines:["E10","E09"],mode:"audit",languages:"chi_sim+eng",
    dpi:200,repair:"off",schema:{template:"vat_invoice"},
  });
  expect(await waitJob(key,job)).toBe("succeeded");
  const result=await api<JobResult>(key,"GET","/api/v1/jobs/"+job+"/result");
  const needs=result.verification.reviews.filter(n=>n.reasons[0]==="OCR_SOURCE_CONFLICT");
  expect(result.document.pages).toHaveLength(2);
  for(const p of result.document.pages){
    const engines=new Set(result.document.candidates?.filter(c=>c.page_index===p.page_index).map(c=>c.engine_id));
    expect(engines).toEqual(new Set(["E10","E09"]));
  }
  const pageIndex=1;
  const pageGroups=needs.filter(n=>n.target==="page:"+pageIndex);
  expect(pageGroups.length).toBeGreaterThan(0);
  const group=pageGroups.at(-1)!;
  expect(group.source_atoms?.length).toBeGreaterThan(0);
  const reviews=await api<{reviews:ReviewRow[]}>(key,"GET","/api/v1/reviews?status=all&job_id="+job+
    "&revision="+result.revision+"&source_page="+pageIndex);
  expect(reviews.reviews).toHaveLength(pageGroups.length);
  const expected=reviews.reviews.find(r=>r.atom_id===group.atom_id)!;
  console.log("2 pages; page groups",needs.length,"second page",pageGroups.length,"selected lines",group.source_atoms!.length);
  await login(page,s.keys.reviewer);
  await page.goto(s.base+"/app/#/jobs/"+job+"/timeline");
  const agents=page.locator(".agent-flow");
  await agents.getByRole("button",{name:"Review OCR conflicts on page 2"}).click();
  const queue=page.locator(".source-queue");
  if (pageGroups.length>1) {
    const badge=group.reasons.find(reason=>reason.startsWith("OCR_REVIEW_GROUP:"))!.split(":")[1]!;
    await queue.locator(".source-groups button").filter({hasText:badge}).click();
  }
  await expect(queue.locator(".review-group-link")).toHaveAttribute("href","#/jobs/"+job+"/reviews/"+expected.id);
  await queue.getByRole("button",{name:"Load evidence"}).click();
  await expect(queue.locator(".hits li[data-current=true]")).toBeVisible();
  await expect(queue.locator(".source-engines")).toContainText("PP-OCRv5 Mobile");
  await expect(queue.locator(".source-engines")).toContainText("Tesseract");
  const active=queue.locator(".hits li[data-current=true]");
  await expect(active.locator(".fragment-match")).toHaveText("304.17");
  await expect(active.locator(".review-alternative").filter({hasText:"E09"})).toContainText("39.54");
  await expect(queue.locator(".hits li:visible")).toHaveCount(group.source_atoms!.length);
  await expect(page.locator("polygon[data-evidence]").first()).toBeInViewport();
  await page.getByRole("button",{name:"中文"}).click();
  await queue.locator(".hits").evaluate(el=>el.scrollIntoView({block:"center"}));
  await page.screenshot({path:info.outputPath("dual.png")});
  await queue.getByRole("button",{name:"返回 ADE 流程"}).click();
  const review=agents.getByRole("button",{name:"审核第 2 页的识别分歧"});
  await expect(review).toBeFocused();
  const compare=agents.locator(".page-compare").nth(1);
  await compare.locator("button").first().click();
  const rows=page.locator(".process-stages .line-readings");
  await expect(rows.locator("select")).toHaveValue("1");
  const read=rows.locator(":scope > article button[data-selected]:visible:enabled").first();
  await read.click();
  await expect(read).toHaveAttribute("data-selected","true");
});
