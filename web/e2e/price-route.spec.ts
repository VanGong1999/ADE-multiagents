import {expect,test} from "@playwright/test";
import {login,state,uploadJob,waitJob} from "./helpers";

test("review a regional price directly from the ADE timeline",async ({page})=>{
  page.setDefaultTimeout(12000);
  const s=state();
  const id=await uploadJob(s.keys.operator,s.files.contract_conflict,{schema:{template:"purchase_contract"}});
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  await page.route("**/api/v1/jobs/"+id+"/trace*",async route=>{
    const response=await route.fetch(), json=await response.json();
    const repair=json.nodes.find((n:{node_id:string})=>n.node_id==="repair");
    repair.quality_summary={attempts:1,accepted:0,diagnoses:1,price_pages:[0],exit_reason:"human_review"};
    await route.fulfill({response,json});
  });
  await login(page,s.keys.reviewer);
  await page.goto(s.base+"/app/#/jobs/"+id+"/timeline");
  const card=page.locator(".price-route");
  await expect(card).toContainText("Regional price check");
  await expect(page.getByText("Reread stopped · Human review")).toBeVisible();
  await page.getByRole("button",{name:"中文"}).click();
  await card.getByRole("button",{name:"第 1 页",exact:true}).click();
  await expect(page.locator(".wb-canvas img").first()).toHaveAttribute("alt","第 1 页");
  await card.getByRole("button",{name:"查看金额审核"}).click();
  await expect(page).toHaveURL(new RegExp(id+"/amounts$"));
  await expect(page.locator(".price-route")).toHaveCount(0);
});
