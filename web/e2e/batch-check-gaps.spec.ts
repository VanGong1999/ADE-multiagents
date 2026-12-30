import {expect,test} from "@playwright/test";
import {api,login,state,uploadJob,waitJob} from "./helpers";

test("incomplete checks exclude unaffected pages and reject stale attempts",async({page},info)=>{
  const s=state(),key=s.keys.operator;
  const id=await uploadJob(key,s.files.contract,{native_text:"auto",engines:["FIXTURE"],repair:"off"},"incomplete-batch-e2e");
  expect(await waitJob(key,id)).toBe("succeeded");
  const {batch_id}=await api<{batch_id:string}>(key,"GET","/api/v1/jobs/"+id);
  const banner=page.locator(".batch-check-focus"), rows=page.locator(".agent-pages > div");
  await login(page,s.keys.reviewer);
  await page.getByRole("button",{name:"中文"}).click();
  // Inject only the failure classification. The backend tests exercise real handoff decoding.
  await page.route("**/api/v1/jobs?**",async route=>{
    const response=await route.fetch(), json=await response.json();
    const report=json.jobs[0]?.progress?.comparison;
    if(report) report.read_gaps=1;
    await route.fulfill({response,json});
  });
  await page.route("**/api/v1/jobs/*/trace**",async route=>{
    const response=await route.fetch(),json=await response.json();
    for(const node of json.nodes) if(node.stage==="reconcile") node.page_outcomes[0].read_gap="reader_failed";
    await route.fulfill({response,json});
  });
  await page.goto(s.base+"/app/#/jobs/batch/"+batch_id);
  await page.locator(".check-filters [data-check=read_gaps]").click();
  await page.locator(".batch-checks").evaluate(el=>el.scrollIntoView({block:"center"}));
  await page.screenshot({path:info.outputPath("batch-injected.png")});
  await page.locator(".gap-link").click();
  await expect(rows).toHaveCount(1);
  await expect(rows.locator(".page-read-gap")).toContainText("识别失败");
  await banner.getByRole("button",{name:"全部页面"}).click();
  await expect(rows).toHaveCount(2);
  await page.goto(s.base+"/app/#/jobs/"+id+"/timeline/checks/99/read_gaps");
  await expect(banner).toContainText("没有匹配页");
  await expect(rows).toHaveCount(0);
});
