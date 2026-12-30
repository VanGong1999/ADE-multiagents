import {expect,test} from "@playwright/test";
import {login,state,uploadJob,waitJob} from "./helpers";

test("unattempted gap opens its original page with coverage polygons", async({page},info)=>{
  const s=state();
  const id=await uploadJob(s.keys.operator,s.files.contract_gap,{
    repair:"off",native_text:"off",schema:{template:"purchase_contract"},mode:"audit"
  });
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  await login(page,s.keys.operator);
  await page.goto(s.base+"/app/#/jobs/"+id+"/timeline");
  const report=page.getByRole("region",{name:"Coverage gap checks"});
  await expect(report.locator("dd").nth(2)).toHaveText(/^[1-9]/);
  await report.locator("summary").click();
  await report.getByRole("button",{name:/Page 2/}).click();
  await expect(page.locator(".wb-canvas img")).toHaveAttribute("alt","Page 2");
  await expect(page.locator(".wb-canvas rect.coverage-gap").first()).toBeVisible();
  await page.getByRole("button",{name:"中文"}).click();
  await expect(report.or(page.locator(".gap-coverage"))).toContainText("未尝试");
  await page.locator(".gap-coverage").evaluate(el=>el.scrollIntoView({block:"center"}));
  await page.screenshot({path:info.outputPath("coverage.png")});
});
