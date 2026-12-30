import {expect,test} from "@playwright/test";
import {login,state,waitJob} from "./helpers";

test("local two-page invoice links both originals in the ADE timeline",async({page},info)=>{
  const s=state();
  await login(page,s.keys.operator);
  await page.locator("nav a",{hasText:"Import"}).click();
  await page.locator("#up-file").setInputFiles(s.files.continued_invoice!);
  await page.locator("#up-layer").selectOption("off");
  await page.locator("#up-schema").selectOption("vat_invoice");
  await page.locator("#up-dpi").selectOption("200");
  const pairs=page.locator("#up-page-pairs");
  await expect(pairs).not.toBeChecked();
  await pairs.check();
  const submitted=page.waitForResponse(r=>r.request().method()==="POST" && r.url().endsWith("/api/v1/jobs"));
  await page.getByRole("button",{name:"Submit",exact:true}).click();
  const response=await submitted;
  expect(response.status()).toBe(202);
  const id=(await response.json()).job_id;
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  await page.goto(s.base+"/app/#/jobs/"+id+"/timeline");
  const panel=page.locator(".ade-page-pairs");
  await expect(panel).toHaveAccessibleName("Parallel page recognition");
  await expect(panel.getByRole("button")).toHaveText(["Page 1","Page 2"]);
  for(const n of [1,2]){
    await panel.getByRole("button",{name:"Page "+n}).click();
    await expect(page.locator(".wb-canvas img")).toHaveAttribute("alt","Page "+n);
  }
  await page.getByRole("button",{name:"中文"}).click();
  await expect(panel).toContainText("双页并行识别");
  await panel.evaluate(el=>el.scrollIntoView({block:"center"}));
  await page.screenshot({path:info.outputPath("pairs.png")});
});
