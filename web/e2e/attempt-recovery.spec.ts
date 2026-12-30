import {expect,test} from "@playwright/test";
import {login,state,uploadJob,waitJob} from "./helpers";

test("the timeline links a lost page retry to both attempts and its original pages",async({page},info)=>{
  const s=state();
  const id=await uploadJob(s.keys.operator,s.files.takeover_contract!,{
    schema:{template:"purchase_contract"},repair:"off",native_text:"off"
  });
  expect(await waitJob(s.keys.operator,id)).toBe("partial");
  await login(page,s.keys.operator);
  await page.goto(s.base+"/app/#/jobs/"+id+"/timeline");
  const report=page.locator(".ade-takeover");
  await expect(report).toHaveAccessibleName("Worker recovery");
  await expect(report.locator("dd")).toHaveText(["1","1","1","0"]);
  const pages=report.locator(".takeover-pages");
  await expect(pages.locator("b")).toHaveText(["Result reused","No matching receipt","Dispatched"]);
  await pages.getByRole("button",{name:/Page 5/}).click();
  await expect(page.locator(".wb-canvas img")).toHaveAttribute("alt","Page 5");
  await report.getByRole("button",{name:/Attempt 1/}).click();
  await expect(page.locator('details[data-node^="recognize#"][data-attempt="1"] > summary')).toBeFocused();
  await report.getByRole("button",{name:/Attempt 2/}).click();
  await expect(page.locator('details[data-node^="recognize#"][data-attempt="2"] > summary')).toBeFocused();
  await page.getByRole("button",{name:"中文"}).click();
  await pages.locator("[data-action=reused]").click();
  await expect(page.locator(".wb-canvas img")).toHaveAttribute("alt",/2/);
  await expect(report).toContainText("复用已有结果");
  await report.evaluate(el=>el.scrollIntoView({block:"center"}));
  await page.screenshot({path:info.outputPath("recovery.png")});
});
