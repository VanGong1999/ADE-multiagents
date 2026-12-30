import {expect,test} from "@playwright/test";
import {login,state,uploadJob,waitJob} from "./helpers";

test("completion without critical values opens an exact review without inventing text",async({page},info)=>{
  const s=state();
  const id=await uploadJob(s.keys.operator,s.files.invoice,{fields:[
    {name:"archive_number",aliases:["归档登记代码"],critical:true,type:"identifier"},
    {name:"delivery_note",aliases:["物流签收凭证"],critical:true,type:"identifier"},
  ]});
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  await login(page,s.keys.reviewer);
  await page.goto(s.base+"/app/#/jobs/"+id);
  const gaps=page.locator(".field-gaps");
  await expect(gaps).toContainText("2 / 2");
  await expect(gaps).toContainText("Check the document template");
  await page.getByRole("button",{name:"中文"}).click();
  await expect(gaps).toContainText("关键字段缺值");
  await page.screenshot({path:info.outputPath("gaps.png")});
  await gaps.getByRole("button",{name:/delivery_note|物流签收凭证/}).click();
  await expect(page.locator('.review-panel[aria-label="field:delivery_note"]')).toBeVisible();
  await expect(page.locator('polygon[data-evidence]')).toHaveCount(0);
  await page.getByRole("button",{name:"返回字段"}).click();
  await expect(page.locator("tr[aria-selected=true]")).toContainText("delivery_note");
});
