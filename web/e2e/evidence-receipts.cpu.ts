import {expect, test} from "@playwright/test";
import {login, state, uploadJob, waitJob} from "./helpers";

test("300 DPI selection follows the operator grant without permitting edits", async ({page}) => {
  const s = state();
  await page.route("**/api/v1/engines", async route => {
    const response = await route.fetch();
    const body = await response.json();
    const cpu = body.engines.find((e: {id:string}) => e.id==="E09");
    body.engines = [cpu, {...cpu, id:"E02", name:"GLM-OCR", default:false,
      kind:"http_external", input_scope:"pinned_pdf_pages", pinned_dpi:300, price_bands:true}];
    await route.fulfill({response, json:body});
  });
  await login(page, s.keys.operator);
  await page.locator("nav a", {hasText:"Import"}).click();
  await page.locator("#up-file").setInputFiles(s.files.invoice);
  await page.locator("#up-engine").selectOption("multi");
  await expect(page.locator("#up-dpi")).toHaveValue("300");
  await expect(page.locator("#up-dpi")).toBeDisabled();
  await expect(page.locator(".queue-dpi").first()).toHaveText("300 DPI");
  await page.locator("#up-engine").selectOption("E09");
  await expect(page.locator("#up-dpi")).toBeEnabled();
});

test("native text skips full-page OCR and shows the recorded receipt in both languages", async ({page}) => {
  const s = state();
  const job = await uploadJob(s.keys.operator, s.files.invoice, {
    engines:["E09"], native_text:"auto", dpi:250, mode:"balanced", repair:"off"
  });
  expect(await waitJob(s.keys.operator,job)).toBe("succeeded");
  await login(page,s.keys.operator);
  await page.goto(`${s.base}/app/#/jobs/${job}/timeline`);
  await expect(page.locator(".ade-origins").first()).toContainText("Evidence digest recorded");
  const route = page.locator(".route-analysis").first();
  await route.locator("summary").click();
  await expect(route.locator(".route-skips")).toContainText("Trusted PDF text layer used");
  await page.getByRole("button",{name:"中文"}).click();
  await expect(route.locator(".route-skips")).toContainText("采用可信 PDF 文本层");
  await expect(page.locator(".ade-origins").first()).toContainText("已记录候选摘要");
});
