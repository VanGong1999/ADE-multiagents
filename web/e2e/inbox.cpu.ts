import {mkdirSync} from "node:fs";
import {expect,test} from "@playwright/test";
import {api,login,state,uploadJob,waitJob} from "./helpers";

test("Batch inbox separates CPU amount suggestions, proposals and confirmed corrections",async({page,browser})=>{
  const s=state();
  const ids:string[]=[];
  for(const name of ["采购合同-华东","采购合同-西南","采购合同-华北"] as const){
    ids.push(await uploadJob(s.keys.operator,s.files[name]!,{
      native_text:"off",dpi:200,schema:{template:"purchase_contract"},languages:"auto",
    },"inbox-cpu-batch-52"));
  }
  for(const id of ids)expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  const {batch_id}=await api<{batch_id:string}>(s.keys.operator,"GET",`/api/v1/jobs/${ids[0]}`);
  const url=s.base+"/app/#/reviews/batch/"+batch_id;
  await login(page,s.keys.reviewer);
  await page.goto(url);
  await expect(page.locator('.inbox-list option[value=amount]')).toHaveText("Amount alerts (2)");
  await page.getByLabel("Review category").selectOption("amount");
  await expect(page.locator(".inbox-entry")).toHaveCount(2);
  await page.locator(".inbox-entry").filter({hasText:"华东"}).click();
  const panel=page.locator(".review-panel");
  await panel.getByRole("button",{name:"Load evidence"}).click();
  await expect(panel.locator(".amount-reread")).toContainText("145,080.32");
  const region=page.locator(".inbox-image svg polygon");
  await expect(region).toBeVisible();
  await panel.locator(".amount-reread button.link").click();
  await panel.getByRole("button",{name:"Use reread as draft"}).click();
  await expect(panel.getByLabel("Corrected value")).toHaveValue("145080.32");
  await expect(panel.getByRole("button",{name:"Accept",exact:true})).toBeDisabled();
  await page.getByRole("button",{name:"中文"}).click();
  const dir="../docs/audit/evidence/phase-52/web";
  mkdirSync(dir,{recursive:true});
  await page.screenshot({path:dir+"/amount-zh.png"});
  await page.getByRole("button",{name:"English"}).click();
  await panel.getByRole("button",{name:"Correct",exact:true}).click();
  await expect(page.locator(".inbox-done")).toBeVisible();
  await page.locator(".inbox-done button").click();
  await expect(page.locator(".inbox-work > header")).toContainText("西南");
  await expect(panel.getByLabel("Corrected value")).toHaveValue("");
  type Result={document_id:string;fields:{name:string;normalized:string|null;review?:{decision:string}}[]};
  const read=(view:string)=>api<Result>(s.keys.operator,"GET",`/api/v1/jobs/${ids[0]}/result?view=${view}`);
  const effective=(result:Result)=>result.fields.find(f=>f.name==="amount");
  expect(effective(await read("reviewed"))?.normalized).toBeNull();
  const other=await browser.newPage({viewport:{width:1440,height:900},locale:"en-US"});
  try{
    await login(other,s.keys.second!);
    await other.goto(url);
    await other.locator("[data-queue=second]").click();
    const review=other.locator(".review-panel");
    await expect(other.locator(".inbox-entry")).toHaveCount(1);
    await expect(review.getByRole("button",{name:"Correct",exact:true})).toBeDisabled();
    await review.getByRole("button",{name:"Load evidence"}).click();
    await review.getByRole("button",{name:"Use proposed value"}).click();
    await review.getByRole("button",{name:"Correct",exact:true}).click();
    await expect(other.locator(".inbox-done")).toBeVisible();
    await other.locator("[data-queue=resolved]").click();
    await expect(other.locator(".inbox-list")).toContainText("华东");
  } finally {await other.close();}
  const result=await read("reviewed");
  expect(effective(await read("extracted"))?.normalized).toBeNull();
  const amount=effective(result);
  expect(amount?.normalized).toBe("145080.32");
  expect(amount?.review?.decision).toBe("correct");
  const output=await api<{download_url:string}>(s.keys.operator,"POST",`/api/v1/documents/${result.document_id}/exports`,{format:"json"});
  const exported=await api<Result>(s.keys.operator,"GET",output.download_url);
  expect(effective(exported)).toEqual(amount);
});
