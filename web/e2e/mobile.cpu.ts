import {expect, test} from "@playwright/test";
import {login,state,uploadJob,waitJob} from "./helpers";

test("local mobile engine availability, scan controls and independent page receipts",async({page},info)=>{
  const s=state();
  await login(page,s.keys.operator);
  await page.locator("nav a",{hasText:"Import"}).click();
  const engines=page.locator("#up-engine");
  await expect(engines).toBeEnabled();
  if(!process.env.OMNIOCR_E2E_PPV5){
    await expect(engines.locator('option[value="E10"]')).toHaveCount(0);
    await expect(page.locator("#up-deskew")).toBeVisible();
    return;
  }
  await page.locator("#up-file").setInputFiles([s.files.invoice,s.files.receipt!]);
  await expect(page.locator("#up-deskew")).toBeVisible();
  await engines.selectOption("E10");
  await expect(page.locator(".mobile-ocr")).toContainText("detects lines");
  await expect(page.locator("#up-deskew")).toBeVisible();
  await expect(page.locator("#up-orientation")).toHaveCount(0);
  await engines.selectOption("dynamic");
  await page.locator("#up-mode").selectOption("balanced");
  await expect(page.locator(".mobile-ocr")).toContainText("small print");
  await engines.selectOption("multi");
  await expect(page.locator("#up-mode")).toHaveValue("audit");
  await page.locator("#up-layer").selectOption("off");
  await page.locator("#up-language").selectOption("chi_sim");
  await page.getByRole("button",{name:"中文"}).click();
  await expect(page.locator(".mobile-ocr")).toContainText("分别识别扫描页");
  await page.screenshot({path:info.outputPath("import-zh.png")});
  await page.getByRole("button",{name:"English"}).click();
  await page.getByRole("button",{name:"Submit",exact:true}).click();
  const jobs=page.getByTestId("upload-queue").locator("code.mono");
  await expect(jobs).toHaveCount(2);
  const ids=await jobs.allTextContents();
  for(const id of ids)expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  for(const id of ids){
    await page.goto(s.base+"/app/#/jobs/"+id+"/timeline");
    const origins=page.locator(".ade-origins").first();
    await expect(origins).toContainText("PP-OCRv5 Mobile");
    await expect(origins).toContainText("Tesseract");
    await expect(origins.locator('[data-failed="false"]')).toHaveCount(2);
  }
  await page.getByRole("button",{name:"中文"}).click();
  await page.locator(".ade-origins").first().scrollIntoViewIfNeeded();
  await page.screenshot({path:info.outputPath("origins-zh.png")});
});

test("mobile scan recovery and page language on a new revision",async({page},info)=>{
  test.skip(!process.env.OMNIOCR_E2E_PPV5,"Requires optional local models");
  const s=state();
  await login(page,s.keys.operator);
  await page.locator("nav a",{hasText:"Import"}).click();
  await page.locator("#up-file").setInputFiles(s.files.receipt_en!);
  await page.locator("#up-engine").selectOption("E10");
  await expect(page.locator("#up-orientation")).toHaveCount(0);
  await page.locator("#up-recovery").check();
  await expect(page.locator("#up-deskew")).toBeChecked();
  await page.locator("#up-layer").selectOption("off");
  await page.locator("#up-language").selectOption("auto");
  await page.getByRole("button",{name:"中文"}).click();
  await page.screenshot({path:info.outputPath("import-zh.png")});
  await page.getByRole("button",{name:"English"}).click();
  await page.getByRole("button",{name:"Submit",exact:true}).click();
  const id=await page.getByTestId("upload-queue").locator("code.mono").innerText();
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  await page.goto(s.base+"/app/#/jobs/"+id+"/timeline");
  const origins=page.locator(".ade-origins").first();
  await expect(origins).toContainText("PP-OCRv5 Mobile");
  await expect(origins.locator('[data-failed="false"]')).toHaveCount(1);
  const trigger=page.locator(".language-trigger");
  await trigger.click();
  const panel=page.locator(".language-sheet");
  await panel.locator("select").selectOption("chi_sim");
  const response=page.waitForResponse(r=>r.request().method()==="POST"&&r.url().endsWith("/page-languages"));
  await panel.locator(".primary").click();
  const rerun=await response;
  expect(rerun.status()).toBe(202);
  const next=(await rerun.json()).job_id;
  expect(next).not.toBe(id);
  expect(await waitJob(s.keys.operator,next)).toBe("succeeded");
  await expect(trigger).toContainText("Simplified Chinese");
});

test("explain the local balanced routing budget and actual engine",async({page},info)=>{
  test.skip(!process.env.OMNIOCR_E2E_PPV5,"Requires optional local models");
  const s=state();
  const id=await uploadJob(s.keys.operator,s.files.table,{
    engines:["E09","E10"],mode:"balanced",native_text:"off",languages:"chi_sim",dpi:300,repair:"off"
  });
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  await login(page,s.keys.operator);
  await page.goto(s.base+"/app/#/jobs/"+id+"/timeline");
  await page.locator(".route-analysis summary").first().click();
  const why=page.locator(".cpu-routing").first();
  await expect(why).toContainText("Scheduled 1 on the first pass");
  await expect(why).toContainText("page limit 6");
  const choice=await why.innerText();
  const origins=page.locator(".ade-origins").first();
  await expect(origins.locator('[data-failed="false"]')).toHaveCount(1);
  await expect(origins).toContainText(choice.includes("bilingual")?"PP-OCRv5 Mobile":"Tesseract");
  await page.getByRole("button",{name:"中文"}).click();
  await expect(why).toContainText("首轮安排 1 次");
  await why.evaluate(el=>el.scrollIntoView({block:"center"}));
  await page.screenshot({path:info.outputPath("route-zh.png")});
});
