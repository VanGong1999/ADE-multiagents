import {expect,test} from "@playwright/test";
import {login,state,uploadJob,waitJob} from "./helpers";

test("expert citations jump to the cited range and expire with the revision",async ({page})=>{
  const s=state();
  page.setDefaultTimeout(15000);
  const job=await uploadJob(s.keys.operator,s.files.contract_conflict,{schema:{template:"purchase_contract"}});
  expect(await waitJob(s.keys.operator,job)).toBe("succeeded");
  await login(page,s.keys.reviewer);
  const path=s.base+"/app/#/jobs/"+job;
  const amount=page.locator(".field-name .mono").filter({hasText:/^amount$/});
  const expert=page.locator(".detail details.expert");
  const alt=expert.locator("table button").first();
  await page.goto(path);
  await amount.click();
  await expert.locator("summary").click();
  await alt.click();
  await expect(page.locator(".wb-canvas img").first()).toHaveAttribute("alt","Page 4");
  await expect(page.locator('.source-lines [aria-current="location"]')).toContainText("18,600.00");
  let changed=false;
  await page.route("**/jobs/"+job+"/result?*",async route=>{
    const response=await route.fetch();
    const data=await response.json();
    for (const field of data.fields) {
      if(field.path==="amount" || field.name==="amount") {
        field.alternatives[0].citation.revision++;
        changed=true;
      }
    }
    await route.fulfill({response,json:data});
  });
  await page.reload();
  await login(page,s.keys.reviewer);
  await page.goto(path);
  await amount.click();
  await expert.locator("summary").click();
  expect(changed).toBe(true);
  await expect(alt).toBeDisabled();
  await expect(page.locator(".source-reading")).toHaveCount(1);
});
