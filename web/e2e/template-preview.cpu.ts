import {expect, test} from "@playwright/test";
import {login, state, uploadJob, waitJob} from "./helpers";

test("try manual templates on a page without rerunning OCR or saving fields", async ({page}) => {
  const s=state();
  const job=await uploadJob(s.keys.operator,s.files.table,{native_text:"auto",auto_template:true});
  expect(await waitJob(s.keys.operator,job)).toBe("partial");
  await login(page,s.keys.operator);
  await page.goto(`${s.base}/app/#/jobs/${job}`);
  const panel=page.locator(".template-route");
  const choice=panel.getByRole("combobox",{name:"Choose template"});
  await expect(choice).toBeVisible();
  const writes:string[]=[];
  page.on("request",r=>{if(r.method()==="POST"&&/\/(rerun|split|local-ocr)\b/.test(r.url()))writes.push(r.url());});
  for(const template of ["purchase_contract","vat_invoice"]){
    await choice.selectOption(template);
    const preview=panel.locator(".template-preview");
    await expect(preview).toBeVisible({timeout:3500});
    const response=page.waitForResponse(r=>r.request().method()==="POST"&&r.url().endsWith("/extract"));
    await preview.getByRole("button",{name:"Preview page 1 fields"}).click();
    const data=await (await response).json();
    expect(data.schema.name).toBe(template);
    expect(data.persisted).toBe(false);
    expect(data.page_index).toBe(0);
    await expect(preview.getByRole("status")).toBeVisible();
  }
  await choice.selectOption("");
  await expect(panel.locator(".template-preview")).toHaveCount(0);
  expect(writes).toEqual([]);
});

test("preview shows located values and clears them when switching templates", async ({page})=>{
  const s=state();
  const job=await uploadJob(s.keys.operator,s.files.unclassified!,{native_text:"auto",auto_template:true});
  expect(await waitJob(s.keys.operator,job)).toBe("partial");
  await login(page,s.keys.operator);
  await page.goto(`${s.base}/app/#/jobs/${job}`);
  const panel=page.locator(".template-route");
  const choice=panel.getByRole("combobox",{name:"Choose template"});
  await choice.selectOption("purchase_contract");
  const preview=panel.locator(".template-preview");
  await preview.getByRole("button",{name:"Preview page 1 fields"}).click();
  await expect(preview).toContainText("明川测试中心");
  await preview.getByRole("button",{name:/18560/}).click();
  await expect(page).toHaveURL(new RegExp(job));
  if(process.env.OMNIOCR_CAPTURE_TEMPLATE==="1"){
    await page.getByRole("button",{name:"中文"}).click();
    await expect(preview.getByRole("status")).toContainText("有原文");
    await panel.screenshot({path:"../docs/audit/evidence/phase-96/preview.png"});
    await page.getByRole("button",{name:"English"}).click();
  }
  await choice.selectOption("vat_invoice");
  await expect(preview).not.toContainText("18560");
  await expect(preview.getByRole("button",{name:"Preview page 1 fields"})).toBeVisible();
});

test("a mixed queue directs each partial result to the matching review without rerunning OCR", async ({page}) => {
  const s = state();
  await login(page, s.keys.operator);
  await page.locator("nav a", {hasText:"Import"}).click();
  await page.locator("#up-file").setInputFiles([s.files.mixed_records!, s.files.table]);
  await page.locator("#up-schema").selectOption("auto");
  await page.locator("#up-layer").selectOption("auto");
  await page.getByRole("button", {name:"Submit", exact:true}).click();
  const queue = page.getByTestId("upload-queue");
  const ids = queue.locator("tbody tr code.mono");
  await expect(ids).toHaveCount(2);
  const [mixed, table] = await ids.allTextContents();
  expect(mixed).not.toEqual(table);
  const panel = queue.locator(".batch-recovery");
  const split = panel.getByRole("link", {name:/Check record boundaries/});
  const choose = panel.getByRole("link", {name:/Choose template/});
  await expect(split).toHaveAttribute("href", "#/jobs/" + mixed, {timeout:60000});
  await expect(choose).toHaveAttribute("href", "#/jobs/" + table, {timeout:60000});
  const writes:string[] = [];
  page.on("request", request => {
    if (request.method() === "POST" && /\/jobs(?:$|\/[^/]+\/rerun)|\/split\b/.test(request.url()))
      writes.push(request.url());
  });
  const target = await choose.getAttribute("href");
  await split.click();
  await expect(page.locator(".record-split .split-preview button")).toHaveCount(2);
  await page.goto(s.base + "/app/" + target);
  await expect(page.locator(".template-route select")).toBeVisible();
  expect(writes).toEqual([]);
});
