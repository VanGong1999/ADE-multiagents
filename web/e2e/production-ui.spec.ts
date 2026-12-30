import { execFileSync } from "node:child_process";
import { mkdirSync, readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

import { expect, test } from "@playwright/test";

import { api, login, state, uploadJob, waitJob } from "./helpers";

const OUT = resolve(dirname(fileURLToPath(import.meta.url)), "../../docs/audit/evidence/phase-7/web");

test("command navigation is keyboard accessible and role filtered", async ({ page }) => {
  await login(page, state().keys.viewer);
  await page.keyboard.press("Control+k");
  const dialog = page.getByRole("dialog", { name: "Quick navigation" });
  await expect(dialog).toBeVisible();
  await expect(dialog.getByRole("link", { name: "Import", exact: true })).toHaveCount(0);
  await dialog.getByRole("searchbox").fill("jobs");
  await dialog.getByRole("link", { name: "Jobs", exact: true }).click();
  await expect(dialog).toBeHidden();
  await expect(page.locator("main h1")).toHaveText("Job center");
  await page.keyboard.press("Control+k");
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
});

test("bounded multi-file import retains individual outcomes", async ({ page }) => {
  const s = state();
  await login(page, s.keys.operator);
  await page.locator("nav a", { hasText: "Import" }).click();
  await expect(page.locator("#up-file")).toHaveAttribute("multiple", "");
  await page.locator("#up-file").setInputFiles(s.files.contract);
  await page.locator("#up-file").setInputFiles(s.files.table);
  await expect(page.getByTestId("upload-queue").locator("tbody tr")).toHaveCount(2);
  await expect(page.getByTestId("pending-files")).toContainText("unconfirmed for 2");
  const leaving = () => window.dispatchEvent(new Event("beforeunload", { cancelable: true }));
  expect(await page.evaluate(leaving)).toBe(false);
  await page.getByRole("button", { name: "Submit", exact: true }).click();
  await expect(page.getByTestId("upload-queue").getByRole("link", { name: "Open job" })).toHaveCount(2);
  await expect(page.getByTestId("pending-files")).toHaveCount(0);
  expect(await page.evaluate(leaving)).toBe(true);
  await expect(page.getByTestId("upload-queue")).toContainText("contract.pdf");
  await expect(page.getByTestId("upload-queue")).toContainText("table.pdf");
});

test("a mixed batch keeps per-file templates, resumes one failed upload and opens the matching results", async ({ page }) => {
  const s = state();
  await login(page, s.keys.operator);
  await page.locator("nav a", { hasText: "Import" }).click();
  await page.locator("#up-file").setInputFiles([s.files.contract, s.files.invoice]);
  await page.locator("#up-schema").selectOption("purchase_contract");
  await page.getByRole("combobox", { name: "Extraction template for invoice.pdf" }).selectOption("vat_invoice");
  await page.locator("#up-language").selectOption("chi_sim");
  await page.getByRole("combobox", {name: "OCR language for invoice.pdf"}).selectOption("eng");
  const keys: string[] = [];
  await page.route(url => url.pathname === "/api/v1/jobs", async route => {
    if (route.request().method() === "POST") {
      const key = route.request().headers()["idempotency-key"];
      if (!key) throw new Error("Batch submission is missing its idempotency key");
      keys.push(key);
      if (keys.length === 2) {
        await route.fulfill({ status: 503, json: { code: "TEMPORARILY_UNAVAILABLE" } });
        return;
      }
    }
    await route.continue();
  });
  await page.getByRole("button", { name: "Submit", exact: true }).click();
  const queue = page.getByTestId("upload-queue");
  const row = (file: string) => queue.locator("tbody tr").filter({ hasText: file });
  await expect(row("invoice.pdf")).toContainText("TEMPORARILY_UNAVAILABLE");
  const contract = await row("contract.pdf").locator("code.mono").innerText();
  await row("contract.pdf").getByRole("link", { name: "Open job" }).click();
  await page.locator("nav a", { hasText: "Import" }).click();
  await expect(row("invoice.pdf")).toContainText("TEMPORARILY_UNAVAILABLE");
  await row("invoice.pdf").getByRole("button", { name: "Retry", exact: true }).click();
  await expect(row("invoice.pdf").locator(".status")).toHaveAttribute("data-value", "succeeded", { timeout: 90000 });
  await expect(row("contract.pdf").locator(".status")).toHaveAttribute("data-value", "succeeded");
  await expect(row("contract.pdf")).toContainText(/\d+ to review/);
  const stages = row("contract.pdf").getByRole("link", {name: /steps finished/});
  await stages.click();
  await expect(page.getByText("OCR language pack for this run · chi_sim")).toBeVisible();
  await expect(page.getByRole("tab", {name: "Process", exact: true})).toHaveAttribute("aria-selected", "true");
  await page.locator("nav a", { hasText: "Import" }).click();
  await row("contract.pdf").getByRole("link", { name: /to review/ }).click();
  await expect(page.getByRole("tab", { name: "Review items", exact: true })).toHaveAttribute("aria-selected", "true");
  await expect(page.getByRole("checkbox", { name: "Show pending items only" })).toBeChecked();
  await expect(page.locator(".tabpanel table").getByRole("button", {name: "contract_no"}).first()).toBeVisible();
  const fieldFilter=page.getByRole("combobox",{name:"Review by field"});
  await fieldFilter.selectOption("contract_no");
  await expect(page.locator(".tabpanel table.data tbody tr")).toHaveCount(1);
  await expect(page.locator(".review-panel")).toBeVisible();
  await fieldFilter.selectOption("");
  await expect(page.locator(".tabpanel table.data tbody tr").nth(1)).toBeVisible();
  await page.locator("nav a", { hasText: "Import" }).click();
  expect(keys).toHaveLength(3);
  expect(keys[0]).not.toBe(keys[1]);
  expect(keys[1]).toBe(keys[2]);
  const invoice = await row("invoice.pdf").locator("code.mono").innerText();
  expect(invoice).not.toBe(contract);
  for (const [id, kind, field] of [[contract, "contract", "contract_no"], [invoice, "invoice", "invoice_no"]] as const) {
    const result = await api<{ fields: { name: string; normalized: string }[]; verification: {drift: {features: {language: string}}} }>(s.keys.operator, "GET", `/api/v1/jobs/${id}/result`);
    expect(result.verification.drift.features.language).toBe(kind === "contract" ? "chi_sim" : "eng");
    expect(result.fields.find(f => f.name === field)?.normalized).toBe(s.truth[kind]?.[field]);
  }
  await page.getByRole("button", { name: "中文" }).click();
  await page.locator(".field-preview > button").click();
  const lookup=page.locator(".batch-lookup");
  await lookup.locator("summary").click();
  const search=lookup.getByRole("searchbox");
  await expect(search).toBeDisabled();
  await lookup.getByRole("checkbox",{name:/contract.pdf/}).check();
  await search.fill("合同编号");
  const answers=lookup.locator(".batch-answers");
  await expect(answers.locator("article")).toHaveCount(1);
  await expect(answers).toContainText(s.truth.contract!.contract_no!);
  await expect(answers.locator("a").first()).toHaveAttribute("href",new RegExp(contract+"/field/[0-9]+/[0-9]+$"));
  await lookup.getByRole("checkbox",{name:/invoice.pdf/}).check();
  await expect(answers.locator("article")).toHaveCount(2);
  await expect(answers).toContainText("可见字段中没有匹配项");
  await lookup.getByRole("checkbox",{name:/contract.pdf/}).uncheck();
  await expect(answers).not.toContainText(s.truth.contract!.contract_no!);
  await lookup.getByRole("button",{name:"条款问答"}).click();
  const questions:string[]=[];
  page.on("request",r=>{
    if(r.url().endsWith("/source-search") && r.postDataJSON().mode==="question") questions.push(r.url());
  });
  await lookup.getByRole("button",{name:"什么时候付款？"}).click();
  await expect(answers.locator("article")).toHaveCount(1);
  expect(questions).toEqual([expect.stringContaining(invoice+"/source-search")]);
  await search.fill("保密和付款怎么约定");
  await lookup.getByRole("button",{name:"查找回答"}).click();
  await expect(lookup).toContainText("请每次选择一个支持的主题");
  await expect(answers.locator("a")).toHaveCount(0);
  await lookup.getByRole("button",{name:"识别正文"}).click();
  const term=s.truth.contract!.contract_no!;
  await search.fill(term);
  const run=lookup.getByRole("button",{name:"搜索正文"});
  const reads:string[]=[];
  page.on("request",r=>{if(r.url().endsWith("/source-search"))reads.push(r.url());});
  await run.click();
  await expect(answers).toContainText("未找到匹配");
  expect(reads).toEqual([expect.stringContaining(invoice+"/source-search")]);
  await lookup.getByRole("checkbox",{name:/contract.pdf/}).check();
  await expect(answers).toHaveCount(0);
  await expect(search).toHaveValue(term);
  let release!:()=>void;
  const held=new Promise<void>(resolve=>{release=resolve;});
  await page.route("**/source-search",async route=>{await held;await route.abort();},{times:1});
  const pending=page.waitForRequest("**/source-search");
  await run.click();
  await pending;
  await lookup.getByRole("button",{name:"停止搜索"}).click();
  release();
  await expect(lookup).toContainText("搜索已停止");
  await expect(answers).toHaveCount(0);
  expect(reads).toHaveLength(2);
  await run.click();
  await expect(answers.locator("article")).toHaveCount(2);
  await expect(answers.locator("mark").first()).toHaveText(term);
  const deepLink=await answers.locator("a").first().getAttribute("href");
  expect(deepLink).toMatch(new RegExp(contract+"/source/1/"));
  await answers.locator("a").first().click();
  await expect(page.locator('.lines button[aria-pressed="true"]')).toContainText(term);
  await expect(page.locator("[data-evidence]").first()).toBeVisible();
  await page.goBack();
  await expect(lookup).toBeVisible();
  await expect(search).toHaveValue(term);
  await expect(answers.locator("mark").first()).toHaveText(term);
  expect(reads).toHaveLength(4);
  await page.locator(".field-preview > button").click();
  const selectInvoice = queue.getByRole("checkbox", { name: /invoice.pdf/ });
  await selectInvoice.uncheck();
  await expect(queue.getByRole("button", { name: "打包下载（1 份）" })).toBeVisible();
  await selectInvoice.check();
  const downloaded = page.waitForEvent("download");
  await queue.getByRole("button", { name: "打包下载（2 份）" }).click();
  const archive = await downloaded;
  expect(archive.suggestedFilename()).toBe("omniocr-2-json.zip");
  await queue.getByText(/下载校验信息/).click();
  const receipt = await queue.getByText(/^SHA-256 /).innerText();
  const verified = execFileSync(resolve(dirname(fileURLToPath(import.meta.url)), "../../.venv/bin/omniocr"), ["verify-export", (await archive.path())!, "--sha256", receipt.slice(8)], { encoding: "utf8" });
  expect(JSON.parse(verified).manifest.kind).toBe("omniocr.batch-export.v1");
  const files = JSON.parse(verified).manifest.files;
  await queue.getByRole("checkbox", {name:"附加 Excel 汇总表"}).check();
  await expect(queue.locator(".batch-receipt")).toHaveCount(0);
  const withBook = page.waitForEvent("download");
  await queue.getByRole("button", { name: "打包下载（2 份）" }).click();
  const book = await withBook;
  expect(book.suggestedFilename()).toBe("omniocr-2-json-summary.zip");
  const checked = execFileSync(resolve(dirname(fileURLToPath(import.meta.url)), "../../.venv/bin/omniocr"), ["verify-export", (await book.path())!], { encoding: "utf8" });
  expect(JSON.parse(checked).manifest).toMatchObject({files, workbook:{path:"summary.xlsx",locale:"zh-CN"}});
  await queue.getByRole("checkbox", {name:"附加 Excel 汇总表"}).uncheck();
  expect(files.map((f: { job_id: string }) => f.job_id)).toEqual([contract, invoice]);
  const dir = resolve(OUT, "../../phase-21/web");
  mkdirSync(dir, { recursive: true });
  await page.screenshot({ path: resolve(dir, "mixed-batch-zh.png") });
  await page.reload();
  await login(page, s.keys.operator);
  await page.goto(`${s.base}/app/#/jobs`);
  await page.getByRole("checkbox", {name: /仅看待审核文件|Files awaiting review/}).check();
  const historical = page.getByRole("row").filter({ hasText: contract });
  await expect(historical.getByRole("link", {name: /项待审核|to review/})).toBeVisible();
  await page.screenshot({path: resolve(dir, "pending-jobs-zh.png")});
  await historical.getByRole("link", {name: /项待审核|to review/}).click();
  await expect(page.getByRole("checkbox", {name: /仅显示待审核项|Show pending items only/})).toBeChecked();
  await page.goto(`${s.base}/app/#/jobs`);
  await expect(historical.getByRole("link", {name: /步已结束|steps finished/})).toBeVisible();
  await historical.getByRole("checkbox").check();
  const saved = page.waitForEvent("download");
  await page.getByRole("button", {name: /打包下载（1 份）|Download ZIP \(1 files\)/}).click();
  expect((await saved).suggestedFilename()).toBe("omniocr-1-json.zip");
});

test("loaded-job search and bilingual dashboard layouts", async ({ browser }) => {
  const s = state();
  const job = await uploadJob(s.keys.operator, s.files.contract);
  expect(await waitJob(s.keys.operator, job)).toBe("succeeded");
  mkdirSync(OUT, { recursive: true });
  for (const locale of ["en-US", "zh-CN"]) {
    const ctx = await browser.newContext({ locale, viewport: { width: 1440, height: 900 } });
    const page = await ctx.newPage();
    await login(page, s.keys.operator);
    await page.goto(`${s.base}/app/#/jobs`);
    await page.getByRole("searchbox").fill(job);
    await expect(page.locator("table.data tbody tr")).toHaveCount(1);
    await expect(page.locator("table.data tbody tr")).toContainText(job);
    await page.getByRole("searchbox").fill("no-matching-job");
    await expect(page.locator("table.data tbody tr")).toHaveCount(0);
    await page.goto(`${s.base}/app/#/overview`);
    await expect(page.getByTestId("overview-metrics")).toBeVisible();
    for (const [width, height] of [[1440, 900], [1280, 800], [1024, 768], [390, 844]] as const) {
      await page.setViewportSize({ width, height });
      await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
      await page.screenshot({ path: `${OUT}/overview-${locale}-${width}.png`, fullPage: true });
    }
    await ctx.close();
  }
});

test("field filtering keeps evidence selection and keyboard navigation coherent", async ({ page }) => {
  const s = state();
  const job = await uploadJob(s.keys.operator, s.files.contract, { schema: { template: "purchase_contract" } });
  expect(await waitJob(s.keys.operator, job)).toBe("succeeded");
  await login(page, s.keys.operator);
  await page.goto(`${s.base}/app/#/jobs/${job}`);
  const fields = page.locator("table[aria-label='Fields']");
  await expect(fields.locator("tbody button").first()).toBeEnabled();
  await page.getByRole("searchbox", { name: "Filter fields" }).fill("contract_no");
  await expect(fields.locator("tbody tr")).toHaveCount(1);
  await fields.locator("tbody button").first().click();
  await expect(page.locator("polygon[data-evidence]").first()).toBeVisible();
  await page.getByRole("searchbox", { name: "Filter fields" }).fill("no-field-matches");
  await expect(fields.locator("tbody tr")).toHaveCount(0);
  await expect(page.getByText("No matching fields", { exact: true })).toBeVisible();
  await page.getByRole("searchbox", { name: "Filter fields" }).fill("");
  await expect(fields.locator("tr[aria-selected=true]")).toContainText("contract_no");
});

test("a reviewer can isolate a missing critical field without a source highlight", async ({page}) => {
  const s = state();
  const job = await uploadJob(s.keys.operator, s.files.contract, {fields: [
    {name: "contract_no", aliases: ["合同编号"], type: "identifier", critical: true},
    {name: "warehouse_ref", aliases: ["仓库收货凭单"], type: "identifier", critical: true},
  ]});
  expect(await waitJob(s.keys.operator, job)).toBe("succeeded");
  await login(page, s.keys.operator);
  await page.goto(`${s.base}/app/#/jobs/${job}`);
  const table = page.getByRole("table", {name: "Fields", exact: true});
  await expect(table.getByRole("row").filter({hasText: "contract_no"})).toContainText("Source pages · 1");
  await table.getByRole("button", {name: /contract_no/}).click();
  await expect(page.locator("polygon[data-evidence]").first()).toBeVisible();
  await page.getByRole("combobox", {name: "Filter by field status"}).selectOption("missing");
  await expect(table.locator("tbody tr")).toHaveCount(1);
  await table.getByRole("button", {name: /warehouse_ref/}).click();
  await expect(page.locator("polygon[data-evidence]")).toHaveCount(0);
  await expect(table.getByRole("row", {selected: true})).toContainText("Missing");
  await expect(table.getByRole("row", {selected: true})).not.toContainText("Source pages");
});

test("a completed extraction step opens its field results", async ({ page }) => {
  const s = state();
  const job = await uploadJob(s.keys.operator, s.files.contract_long, { schema: { template: "purchase_contract" } });
  expect(await waitJob(s.keys.operator, job)).toBe("succeeded");
  await login(page, s.keys.operator);
  await page.goto(`${s.base}/app/#/jobs/${job}`);
  await page.locator(".wb-foot .stage-chip", { hasText: "Extract fields" }).click();
  const step = page.locator('.process-stages details[data-node="extract"]');
  await expect(step).toHaveAttribute("open", "");
  await expect(step).toContainText("Depends on");
  await page.getByRole("button", {name: "Verify run evidence"}).click();
  await expect(page.getByText(/Readable, intact artifact references: [1-9]/)).toBeVisible();
  await expect(page.getByText(/Assembly request digests checked: .*mismatches: 0/)).toBeVisible();
  await step.getByRole("button", {name: "Stage inputs and calls"}).click();
  const inputs = step.getByRole("table", {name: "Input manifest digest"});
  await expect(inputs.getByRole("columnheader", {name: "Materialized"})).toBeVisible();
  await expect(inputs.locator("tbody tr").first()).toBeVisible();
  const budget=step.getByRole("region",{name:"Context usage"});
  await expect(budget.getByRole("meter")).toHaveCount(4);
  await expect(budget).toContainText("Checkpoint · retained");
  await expect(step.locator(".receipt-calls")).toContainText("Local · Succeeded");
  await expect(step.locator(".receipt-calls")).toContainText(/\d+ inputs/);
  await expect(inputs.locator("tbody button").first()).toHaveAttribute("aria-pressed","true");
  await inputs.getByRole("button",{name:"Input snapshot 1",exact:true}).click();
  await expect(budget).toContainText("Checkpoint · retained 1");
  await inputs.locator("tbody button").first().click();
  await expect(step.locator(".ade-receipts")).not.toContainText("合同编号");
  await page.getByRole("button", {name: "中文"}).click();
  const dir = resolve(OUT, "../../phase-44/web");
  mkdirSync(dir, {recursive: true});
  await expect(step.locator(".context-usage")).toContainText("上下文用量");
  await step.locator(".context-usage").evaluate(el=>el.scrollIntoView({block:"center"}));
  expect(await page.locator(".wb-foot").evaluate(el=>el.scrollWidth-el.clientWidth)).toBeLessThanOrEqual(1);
  await page.screenshot({path: resolve(dir, "stage-inputs-zh.png")});
  await page.getByRole("button", {name: "English"}).click();
  await step.getByRole("button", { name: "View Fields" }).click();
  await expect(page.getByRole("tab", { name: "Fields" })).toHaveAttribute("aria-selected", "true");
  await expect(page.getByRole("table", { name: "Fields" })).toContainText("contract_no");
  await page.getByRole("combobox", { name: "Export format" }).selectOption("markdown");
  const download = page.waitForEvent("download");
  await page.getByRole("button", { name: "Export Markdown" }).click();
  expect((await download).suggestedFilename()).toMatch(/-r\d+\.md$/);
  await page.getByRole("tab", { name: "Parsed page" }).click();
  await page.getByLabel("Requested granularity").selectOption("word");
  const token = page.locator(".parsed-page ol button:enabled").first();
  await token.click();
  await expect(page.locator("polygon[data-evidence]").first()).toBeVisible();
});


test("import pins a published workspace schema and its selected recognition language", async ({ page }) => {
  const s = state();
  const row = await api<{id: string}>(s.keys.admin, "POST", "/api/v1/schemas", {
    name: "custom_import", field_names: ["payment_reference"],
  });
  await api(s.keys.admin, "POST", `/api/v1/schemas/${row.id}/publish`, { allow_breaking: false });
  await login(page, s.keys.operator);
  await page.locator("nav a", { hasText: "Import" }).click();
  await page.locator("#up-schema").selectOption(`registry:${row.id}`);
  await page.locator("#up-language").selectOption("eng");
  await page.locator("#up-file").setInputFiles(s.files.contract);
  await page.getByRole("button", {name:"Submit", exact:true}).click();
  const jobId = await page.getByTestId("upload-queue").locator("code").innerText();
  expect(await waitJob(s.keys.operator, jobId)).toBe("succeeded");
  const result = await api<{verification: {drift: {features: {language: string}}}}>(
    s.keys.operator, "GET", `/api/v1/jobs/${jobId}/result`,
  );
  expect(result.verification.drift.features.language).toBe("eng");
  await page.getByRole("link", {name: "Open job"}).click();
  await expect(page.getByRole("table", {name:"Fields"})).toContainText("payment_reference");
});

test("first local workspace key opens the matching workspace", async ({ page }) => {
  const s = state();
  const repo = resolve(dirname(fileURLToPath(import.meta.url)), "../..");
  const dir = resolve(dirname(s.files.contract), "..");
  await page.goto(s.base + "/app/");
  await page.locator("#api-key").fill("invalid-test-only");
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page.getByRole("alert")).toBeVisible();
  await expect(page.locator("#api-key")).toHaveValue("");
  await page.getByText("How do I get a sign-in key?").click();
  await expect(page.getByText("omniocr workspace init", { exact: true })).toBeVisible();
  const result = execFileSync(resolve(repo, ".venv/bin/python"), [
    "-m", "omniocr.cli.main", "workspace", "init", "--var", dir,
  ], { cwd: repo, encoding: "utf8", env: { PATH: "/usr/bin:/bin" } });
  const init: { key_file: string; workspace_id: string } = JSON.parse(result);
  await page.locator("#api-key").fill(readFileSync(init.key_file, "utf8").trim());
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page.locator(".workspace-id")).toHaveAttribute("title", init.workspace_id);
});

test("workspace search finds an older job before loading more", async ({ page }) => {
  const s = state();
  const older = await uploadJob(s.keys.operator, s.files.invoice);
  const newer = await uploadJob(s.keys.operator, s.files.contract);
  await login(page, s.keys.operator);
  // Exercise the real cursor API with two files and a one-row window.
  await page.route("**/api/v1/jobs?**", async route => {
    const url = new URL(route.request().url());
    url.searchParams.set("limit", "1");
    await route.continue({ url: url.toString() });
  });
  await page.goto(`${s.base}/app/#/jobs`);
  const rows = page.locator("table.data tbody tr");
  await expect(rows).toHaveCount(1);
  await expect(rows.first()).toContainText(newer);
  const search = page.getByRole("searchbox", { name: "Search workspace jobs" });
  await search.fill(older);
  await expect(rows.first()).toContainText(older);
  await waitJob(s.keys.operator, older);
  await page.getByRole("button", { name: "Refresh" }).click();
  await rows.first().getByRole("button", { name: "Rerun" }).click();
  const receipt = page.getByRole("link", { name: "Open new job" });
  await expect(receipt).toBeVisible();
  const rerunHref = await receipt.getAttribute("href");
  expect(rerunHref).toMatch(/jobs\/job_/);
  expect(rerunHref).not.toContain(older);
  await search.fill("definitely-absent.pdf");
  await expect(page.getByText("No jobs match these filters.")).toBeVisible();
  await search.fill("");
  await receipt.click();
  await expect(page.locator(".workbench")).toBeVisible();
  expect(page.url()).toContain(rerunHref!);
});

test("source clicks distinguish two cited regions on a rotated line", async ({page}) => {
  const s = state();
  const id = await uploadJob(s.keys.operator, s.files.contract, {schema: {template: "purchase_contract"}});
  expect(await waitJob(s.keys.operator, id)).toBe("succeeded");
  await login(page, s.keys.operator);
  // Two field references share the same parent line and only differ in their cited area.
  await page.route(url => url.pathname === `/api/v1/jobs/${id}/result`, async route => {
    const response = await route.fetch();
    const data = await response.json();
    const line = data.document.pages[0].atoms.find((a: {kind: string}) => a.kind === "line");
    const xs = line.polygon.map(([x]: number[]) => x);
    const ys = line.polygon.map(([,y]: number[]) => y);
    const left = Math.min(...xs), right = Math.max(...xs), mid = (left + right) / 2;
    const top = Math.min(...ys), bottom = Math.max(...ys);
    data.fields = ["left_part", "right_part"].map((name, i) => {
      const x0 = i ? mid : left, x1 = i ? right : mid;
      return {...data.fields[0], name, path: name, evidence: [{
        ...data.fields[0].evidence[0], page_index: 0, atom_id: line.atom_id,
        polygon: [[x0, top], [x1, top], [x1, bottom], [x0, bottom]],
      }]};
    });
    await route.fulfill({response, json: data});
  });
  await page.goto(`${s.base}/app/#/jobs/${id}`);
  await page.getByRole("button", {name: /left_part/}).click();
  await page.getByRole("searchbox", {name: "Filter fields"}).fill("left_part");
  await page.getByRole("button", {name: "Zoom in"}).click();
  await page.getByRole("button", {name: "Rotate 90°"}).click();
  const line = page.locator("polygon.line.selected").first();
  await line.scrollIntoViewIfNeeded();
  const box = (await line.boundingBox())!;
  await page.mouse.click(box.x + box.width / 2, box.y + box.height * 0.75);
  await expect(page.locator('tr[aria-selected="true"]')).toContainText("right_part");
});

test("reviewer compares an annex amount and drafts a correction from its source", async ({page}) => {
  const s = state();
  const job = await uploadJob(s.keys.operator, s.files.contract_conflict, {schema:{template:"purchase_contract"}});
  expect(await waitJob(s.keys.operator,job)).toBe("succeeded");
  await login(page,s.keys.reviewer);
  await page.goto(`${s.base}/app/#/jobs/${job}/reviews`);
  await page.getByRole("button",{name:"amount",exact:true}).click();
  const panel = page.locator(".review-panel");
  await panel.getByRole("button",{name:"Load evidence"}).click();
  await expect(panel.getByRole("heading",{name:"Compare conflicting sources"})).toBeVisible();
  await panel.getByRole("button",{name:"Use as correction draft"}).click();
  await expect(panel.getByLabel("Corrected value")).toHaveValue("18600.00");
  await expect(panel.getByRole("button", {name:"Accept",exact:true})).toBeDisabled();
  await expect(panel.getByRole("button",{name:"Page 4",exact:true})).toHaveAttribute("aria-pressed","true");
  await expect(panel.getByRole("button",{name:"Page 4 · Alternative 18600.00",exact:true})).toHaveAttribute("aria-pressed","true");
  await expect(page.locator(".wb-canvas img")).toHaveAttribute("alt","Page 4");
  await expect(page.locator("polygon[data-evidence]").first()).toBeInViewport();
  await page.getByRole("button",{name:"中文"}).click();
  const dir = resolve(OUT, "../../phase-25/web");
  mkdirSync(dir, {recursive:true});
  await page.screenshot({path:resolve(dir,"annex-review.png")});
  await page.getByRole("button",{name:"English"}).click();
  await panel.getByRole("button",{name:"Correct",exact:true}).click();
  await expect(panel.getByRole("status").filter({hasText:"Decision recorded"})).toBeVisible();
  const other = await page.context().browser()!.newContext();
  try {
    const second = await other.newPage();
    await login(second, s.keys.admin);
    await second.goto(`${s.base}/app/#/jobs/${job}/reviews`);
    await second.getByRole("button", {name:"amount", exact:true}).click();
    const review = second.locator(".review-panel");
    await review.getByRole("button", {name:"Load evidence"}).click();
    await review.getByRole("button", {name:"Use proposed value"}).click();
    await review.getByRole("button", {name:"Correct", exact:true}).click();
    await expect(review.getByRole("status").filter({hasText:"Decision recorded"})).toBeVisible();
    await second.getByRole("tab", {name:"Fields", exact:true}).click();
    await second.locator(".field-name").filter({hasText:"amount"}).first().click();
    const detail = second.locator(".detail");
    await expect(detail).toContainText("18600.00");
    await expect(detail.locator(".status")).toHaveText(/Manually corrected/);
    await expect(second.locator('tr[aria-selected="true"] .status')).toHaveText(/Manually corrected/);
    const image = second.locator(".wb-canvas img");
    await expect(image).toHaveAttribute("alt","Page 4");
    await detail.getByRole("button", {name:"Original value · Page 1"}).click();
    await expect(image).toHaveAttribute("alt","Page 1");
    await detail.getByRole("button", {name:"Page 4", exact:true}).click();
    await expect(image).toHaveAttribute("alt","Page 4");
    await expect(second.locator("polygon[data-evidence]").first()).toBeInViewport();
    await second.getByRole("button",{name:"中文"}).click();
    await second.screenshot({path:resolve(dir,"approved-annex.png")});
  } finally {
    await other.close();
  }
});

test("ADE agent workflow links actual assignments to source pages and tool permissions", async ({page}) => {
  const s = state();
  const job = await uploadJob(s.keys.operator, s.files.contract_conflict, {schema: {template:"purchase_contract"}});
  expect(await waitJob(s.keys.operator,job)).toBe("succeeded");
  await login(page,s.keys.operator);
  await page.goto(`${s.base}/app/#/jobs/${job}/timeline`);
  const team = page.getByRole("region",{name:"ADE agent workflow"});
  await expect(team).toContainText("9 roles");
  await expect(team).toContainText("Single source");
  await team.getByRole("button",{name:"Page 4",exact:true}).click();
  await expect(page.locator(".wb-canvas img")).toHaveAttribute("alt","Page 4");
  await page.getByRole("button",{name:"中文"}).click();
  const dir = resolve(OUT, "../../phase-44/web");
  mkdirSync(dir, {recursive:true});
  await page.locator(".agent-flow").evaluate(el => el.scrollIntoView({block:"start"}));
  const timing = page.locator(".agent-times");
  await timing.locator("summary").click();
  await expect(timing.locator(".time-row")).toHaveCount(9);
  await timing.evaluate(el => el.scrollIntoView({block:"center"}));
  await page.screenshot({path:resolve(OUT,"../../phase-29/web/agent-timing-zh.png")});
  await timing.getByRole("button",{name:"排队", exact:true}).click();
  await expect(timing).toContainText("等待上游");
  await timing.locator(".time-row").first().click();
  await expect(page.locator(".process-stages summary:focus")).toHaveCount(1);
  await timing.locator("summary").click();
  await page.getByRole("button",{name:"English"}).click();
  await team.getByRole("button",{name:/Finalizer/}).click();
  const final = page.locator('details[data-node="finalize"]');
  await expect(final).toContainText("Sole commit role");
  await final.locator(".step-links").getByRole("button",{name:/Repair/}).click();
  const repair = page.locator('details[data-node="repair"]');
  await expect(repair.locator("summary")).toBeFocused();
  await expect(repair.locator(".step-links")).toContainText(["Verifier · Attempt", "Finalizer · Attempt"]);
  await page.getByRole("button",{name:"中文"}).click();
  await repair.scrollIntoViewIfNeeded();
  await page.screenshot({path:resolve(dir,"step-links-zh.png")});
  await page.getByRole("button",{name:"English"}).click();
  await repair.locator(".step-links").getByRole("button",{name:/Finalizer/}).click();
  await expect(final.locator("summary")).toBeFocused();
  await final.getByRole("button", {name:"Stage inputs and calls"}).click();
  await final.getByText(/Tool authorization/).click();
  await expect(final.getByText("revision.commit",{exact:true})).toBeVisible();
  await expect(final.getByText("review.open",{exact:true})).toBeVisible();
});

test("hybrid ADE conflict opens paired OCR readings in the reviewer workspace", async ({page}) => {
  const s = state();
  const job = await uploadJob(s.keys.operator, s.files.hybrid, {native_text:"auto", engines:["FIXTURE"], repair:"off"});
  expect(await waitJob(s.keys.operator,job)).toBe("succeeded");
  await login(page,s.keys.reviewer);
  await page.goto(`${s.base}/app/#/jobs/${job}/timeline`);
  const team = page.getByRole("region",{name:"ADE agent workflow"});
  await expect(team).toContainText("Text conflict");
  await expect(team.locator(".ade-origins").first()).toContainText("Mock data");
  await expect(team.locator(".ade-origins").first()).toContainText("PDF text");
  await team.getByRole("button",{name:/Issues only/}).click();
  await team.getByRole("button",{name:"Open review items"}).click();
  await page.getByRole("row").filter({hasText:"Recognition sources disagree"}).getByRole("button", {name:"Page 1"}).click();
  const panel = page.locator(".review-panel");
  await panel.getByRole("button",{name:"Load evidence"}).click();
  const anchor = panel.locator(".hits li[data-current=true]");
  await expect(anchor.locator(".review-alternative")).toHaveCount(2);
  await expect(anchor.locator('[data-differs="true"]')).toContainText("18,600.00");
  await expect(anchor.locator('[data-differs="false"]')).toContainText("654,159.32");
  await expect(anchor.locator('[data-differs="false"]')).toContainText("PDF_TEXT");
  await expect(page.locator("polygon[data-evidence]").first()).toBeInViewport();
  await page.getByRole("button",{name:"中文"}).click();
  await anchor.evaluate(el => el.scrollIntoView({block:"center"}));
  const dir = resolve(OUT, "../../phase-44/web");
  mkdirSync(dir, {recursive:true});
  await page.screenshot({path:resolve(dir,"source-conflict-zh.png")});
});

test("reviewer follows every OCR discrepancy on the same page", async ({page}) => {
  const s = state();
  const job = await uploadJob(s.keys.operator, s.files.hybrid_multi, {native_text:"auto", engines:["FIXTURE"], repair:"off"});
  expect(await waitJob(s.keys.operator,job)).toBe("succeeded");
  await login(page,s.keys.reviewer);
  await page.goto(`${s.base}/app/#/jobs/${job}/reviews`);
  await page.getByRole("row").filter({hasText:"Recognition sources disagree"}).getByRole("button", {name:"Page 1"}).click();
  const panel = page.locator(".review-panel");
  await panel.getByRole("button",{name:"Load evidence"}).click();
  const current = panel.locator(".hits li[data-current=true]");
  const next = panel.getByRole("button", {name:"Next difference"});
  const prev = panel.getByRole("button", {name:"Previous difference"});
  await expect(panel).toContainText("3 lines to review");
  await expect(panel.locator(".hits li:visible")).toHaveCount(3);
  await expect(prev).toBeDisabled();
  await expect(current).toContainText("HT-2025-9999");
  const highlight = page.locator("polygon[data-evidence]").first();
  await expect(highlight).toBeInViewport();
  const first = await highlight.getAttribute("points");
  await next.click();
  await expect(current).toContainText("18,600.00");
  await expect(highlight).not.toHaveAttribute("points", first!);
  await next.click();
  await expect(current).toContainText("2023-09-17");
  await expect(next).toBeDisabled();
  await panel.getByLabel("Show adjacent lines").check();
  await expect(panel.locator(".hits li:visible")).toHaveCount(7);
  await panel.getByLabel("Show adjacent lines").uncheck();
  await prev.click();
  await expect(current).toContainText("18,600.00");
  await page.getByRole("button",{name:"中文"}).click();
  const dir = resolve(OUT, "../../phase-44/web");
  mkdirSync(dir, {recursive:true});
  await panel.locator(".difference-nav").evaluate(el => el.scrollIntoView({block:"center"}));
  await page.screenshot({path:resolve(dir,"multi-conflict-zh.png")});
  await page.getByRole("button",{name:"English"}).click();
  await panel.getByRole("button",{name:"Accept", exact:true}).click();
  await expect(panel.getByRole("status").filter({hasText:"Decision recorded"})).toBeVisible();
});

test("a mixed batch isolates OCR conflicts and opens the filtered job reviews", async ({page},info) => {
  const s = state();
  await login(page,s.keys.operator);
  await page.locator("nav a", {hasText:"Import"}).click();
  await page.locator("#up-file").setInputFiles([s.files.hybrid_multi, s.files.hybrid]);
  await page.locator("#up-layer").selectOption("auto");
  await page.getByRole("combobox",{name:"PDF text layer for hybrid.pdf",exact:true}).selectOption("off");
  await page.getByRole("button",{name:"Submit",exact:true}).click();
  const queue = page.getByTestId("upload-queue");
  const primary = queue.getByRole("row").filter({hasText:"hybrid_multi.pdf"});
  const other = queue.getByRole("row").filter({hasText:"hybrid.pdf"});
  await expect(primary.getByRole("link",{name:/OCR conflicts/})).toBeVisible({timeout:90000});
  await expect(other.locator(".status")).toHaveAttribute("data-value","succeeded",{timeout:90000});
  await expect(other).toContainText("Image OCR only");
  await expect(other.getByRole("link",{name:/OCR conflicts/})).toHaveCount(0);
  const id = await primary.locator("code.mono").innerText();
  const secondId = await other.locator("code.mono").innerText();
  const receipts = page.locator(".batch-steps .first-read");
  // The trusted layer has readings. The fixture provider must never count as real OCR.
  await expect(receipts).toHaveCount(1);
  await expect(receipts).toContainText("PDF text × 1");
  await expect(receipts).toContainText("Dual OCR 0/1");
  await expect(receipts).toHaveAttribute("href",new RegExp(id+"/timeline/recognize/1$"));
  const preview=queue.getByTestId("export-check");
  await expect(preview).toContainText("Pending reviews");
  await expect(preview).toContainText("1/2 selected files");
  await preview.locator("summary").click();
  await expect(preview.locator("details > div")).toHaveCount(2);
  await expect(preview.getByRole("link",{name:/Dual OCR/})).toHaveAttribute("href",new RegExp(id+"/timeline/recognize/1$"));
  const includeOther=queue.getByRole("checkbox",{name:"Include hybrid.pdf in download"});
  await includeOther.uncheck();
  await expect(preview).toContainText("1/1 selected files");
  await expect(preview.locator("details > div")).toHaveCount(1);
  await includeOther.check();
  const excel=queue.getByRole("checkbox",{name:"Include Excel summary"});
  await excel.check();
  await expect(preview).toContainText("summary.xlsx");
  const cellToggle=queue.getByRole("checkbox",{name:"Include table cells"});
  await cellToggle.check();
  await expect(preview).toContainText("Merged cells appear once");
  await page.route("**/api/v1/exports/batch",async route=>{
    expect(route.request().postDataJSON()).toMatchObject({include_table_cells:true,workbook_locale:"en"});
    await route.fulfill({status:422,json:{code:"EXPORT_TOO_LARGE",message:"Limit"}});
  },{times:1});
  await queue.locator(".batch-export-bar button.primary").click();
  await queue.getByRole("button",{name:"Remove cell details"}).click();
  await expect(cellToggle).not.toBeChecked();
  await expect(excel).toBeChecked();
  await excel.uncheck();
  await expect(cellToggle).toHaveCount(0);
  await expect(preview).not.toContainText("summary.xlsx");
  await expect(preview).toContainText("Pending reviews");
  await preview.locator("summary").click();
  const download = queue.locator(".batch-export-bar button.primary");
  await page.route("**/api/v1/exports/batch",async route=>{
    const body=route.request().postDataJSON();
    expect(Object.keys(body.review_snapshots).sort()).toEqual([id,secondId].sort());
    expect(body.review_snapshots[id]).toMatch(/^[a-f0-9]{64}$/);
    body.review_snapshots[id]="0".repeat(64);
    await route.continue({postData:JSON.stringify(body)});
  },{times:1});
  await download.click();
  await expect(queue.locator(".batch-stale")).toContainText("Jobs or reviews changed");
  await expect(queue.locator(".batch-receipt")).toHaveCount(0);
  const refresh = page.waitForResponse(r=>r.url().includes("/api/v1/jobs?") && r.ok());
  await queue.locator(".batch-stale button").click();
  await refresh;
  await expect(queue.locator(".batch-stale")).toHaveCount(0);
  const [zip]=await Promise.all([page.waitForEvent("download"),download.click()]);
  expect(await zip.failure()).toBeNull();
  await expect(queue.locator(".batch-receipt")).toBeVisible();
  const otherTrace = await api<{nodes:{node_id:string;page_outcomes?:{sources:number}[]}[]}>(
    s.keys.operator,"GET",`/api/v1/jobs/${secondId}/trace`);
  expect(otherTrace.nodes.find(n=>n.node_id==="reconcile")?.page_outcomes?.[0]?.sources).toBe(1);
  await page.getByRole("button",{name:"中文"}).click();
  await page.screenshot({path:info.outputPath("batch-layers-zh.png")});
  await page.getByRole("button",{name:"English"}).click();
  await primary.getByRole("link",{name:/OCR conflicts/}).click();
  await expect(page.getByRole("checkbox",{name:"OCR conflicts only"})).toBeChecked();
  await expect(page.locator(".tabpanel tbody tr")).toHaveCount(1);
  await page.locator("nav a", {hasText:"Jobs"}).click();
  await page.getByRole("checkbox",{name:"Pending OCR conflicts only"}).check();
  await expect(page.getByRole("row").filter({hasText:id})).toContainText("OCR conflicts");
  await expect(page.getByRole("row").filter({hasText:secondId})).toHaveCount(0);
});

test("missing contract identifier requires independent selection of a source line", async ({page}) => {
  const s = state();
  const job = await uploadJob(s.keys.operator, s.files.contract, {fields:[
    {name:"contract_ref", aliases:["本项目协议编号"], type:"identifier", critical:true},
  ]});
  expect(await waitJob(s.keys.operator,job)).toBe("succeeded");
  const other = await page.context().browser()!.newContext();
  try {
    const second = await other.newPage();
    for (const who of [page,second]) {
      await login(who,who===page ? s.keys.reviewer : s.keys.admin);
      await who.goto(`${s.base}/app/#/jobs/${job}/reviews`);
      await who.getByRole("button",{name:"contract_ref",exact:true}).click();
      const panel = who.locator(".review-panel");
      await expect(panel.getByRole("button",{name:"Accept",exact:true})).toHaveCount(0);
      const find = panel.getByRole("button",{name:"Find source lines"});
      const search = panel.getByLabel("Source text",{exact:true});
      if (who===page) {
        await search.fill("不存在的协议号");
        await find.click();
        await expect(panel).toContainText("No source lines found");
        await expect(panel.getByRole("button",{name:"Keep missing"})).toBeEnabled();
        await search.fill("合同编号");
      } else {
        await panel.getByLabel("Page number").fill("1");
      }
      await find.click();
      const row = panel.locator(".hits li").filter({hasText:"合同编号"}).first();
      const id = (await row.innerText()).match(/合同编号：([^\s]+)/)?.[1];
      expect(id).toBeTruthy();
      if (who===page) await panel.getByLabel("Corrected value").fill(id!);
      else await panel.getByRole("button",{name:"Use proposed value"}).click();
      const correct = panel.getByRole("button",{name:"Correct",exact:true});
      await expect(correct).toBeDisabled();
      await row.getByRole("button",{name:"Select source line"}).click();
      await expect(correct).toBeEnabled();
      await expect(who.locator("polygon[data-evidence]").first()).toBeInViewport();
      if (who===page) {
        await who.getByRole("button",{name:"中文"}).click();
        const dir = resolve(OUT,"../../phase-28/web");
        mkdirSync(dir,{recursive:true});
        await who.screenshot({path:resolve(dir,"missing-source-zh.png")});
        await who.getByRole("button",{name:"English"}).click();
      }
      await correct.click();
      await expect(panel.getByRole("status").filter({hasText:"Decision recorded"})).toBeVisible();
    }
    await second.getByRole("tab",{name:"Fields",exact:true}).click();
    const row = second.locator(".field-name").filter({hasText:"contract_ref"}).first();
    await row.click();
    await expect(second.locator('tr[aria-selected="true"] .status')).toHaveText(/Manually corrected/);
    await expect(second.locator("polygon[data-evidence]").first()).toBeInViewport();
  } finally {
    await other.close();
  }
});

test("a missing OCR line can be transcribed from a verified image region", async ({page}) => {
  const s = state();
  const job = await uploadJob(s.keys.operator, s.files.contract_gap, {
    repair:"off", native_text:"off", fields:[{name:"annex_item", aliases:["附件第一项"]}],
  });
  expect(await waitJob(s.keys.operator,job)).toBe("succeeded");
  await login(page,s.keys.reviewer);
  await page.goto(`${s.base}/app/#/jobs/${job}/reviews`);
  await page.getByRole("button",{name:"annex_item",exact:true}).click();
  const panel = page.locator(".review-panel");
  await panel.getByLabel("Page number").fill("2");
  await panel.getByRole("button",{name:"Find source lines"}).click();
  await panel.getByRole("button",{name:"Select image region"}).first().click();
  await expect(panel).toContainText("image only");
  await expect(page.locator(".wb-canvas img")).toHaveAttribute("alt","Page 2");
  await expect(page.locator("polygon[data-evidence]").first()).toBeInViewport();
  await page.getByRole("button",{name:"中文"}).click();
  const dir = resolve(OUT,"../../phase-28/web");
  mkdirSync(dir,{recursive:true});
  await page.screenshot({path:resolve(dir,"visual-gap-zh.png")});
  await page.getByRole("button",{name:"English"}).click();
  await panel.getByLabel("Corrected value").fill("1.");
  await panel.getByRole("button",{name:"Correct",exact:true}).click();
  await expect(panel.getByRole("status").filter({hasText:"Decision recorded"})).toBeVisible();
  const result = await api<{fields:{name:string; evidence:unknown[]; review:{visual_region:{page_index:number}}}[]}>(
    s.keys.reviewer,"GET",`/api/v1/jobs/${job}/result?view=reviewed`);
  const field = result.fields.find(f=>f.name==="annex_item");
  expect(field?.evidence).toEqual([]);
  expect(field?.review.visual_region.page_index).toBe(1);
  await page.getByRole("tab",{name:"Fields",exact:true}).click();
  await page.locator(".field-name").filter({hasText:"annex_item"}).first().click();
  await expect(page.locator(".detail")).toContainText("Image region on page 2");
  await expect(page.locator("polygon[data-evidence]").first()).toBeInViewport();
});

test("reread receipt distinguishes a table from its surrounding crop", async ({page}) => {
  const s = state();
  const job = await uploadJob(s.keys.operator,s.files.invoice_gap,{mode:"accurate",native_text:"off",dpi:200,schema:{template:"vat_invoice"}});
  expect(await waitJob(s.keys.operator,job)).toBe("succeeded");
  await login(page,s.keys.operator);
  await page.goto(`${s.base}/app/#/jobs/${job}/timeline`);
  await page.locator('details[data-node="repair"] > summary').click();
  const scope = page.locator(".repair-scope").first();
  await expect(scope).toContainText(/\d+ lines in table/);
  const card = scope.locator("..");
  await card.getByRole("button",{name:"Show reread area"}).click();
  const table=page.locator(".wb-canvas rect.repair-target");
  const crop=page.locator(".wb-canvas rect.repair-region");
  await expect(table).toBeVisible();
  expect(Number(await table.getAttribute("width"))).toBeLessThan(Number(await crop.getAttribute("width")));
  await page.getByRole("button",{name:"中文"}).click();
  await card.evaluate(el=>el.scrollIntoView({block:"center"}));
  await page.screenshot({path:resolve(OUT,"../../phase-29/web/table-scope-zh.png")});
});

test("batch recovery preserves accepted jobs after a lost response without touching successful files", async ({page}) => {
  const s = state();
  await login(page,s.keys.operator);
  await page.locator("nav a",{hasText:"Import"}).click();
  const original:string[] = [];
  const replies:{id:string;key:string;status:number}[] = [];
  page.on("response",async response=>{
    if (new URL(response.url()).pathname !== "/api/v1/jobs" || response.request().method() !== "POST") return;
    const id = (await response.json()).job_id;
    original.push(id);
    if (original.length < 3) await api(s.keys.operator,"POST",`/api/v1/jobs/${id}/cancel`);
  });
  await page.route("**/api/v1/jobs/*/rerun",async route=>{
    const response = await route.fetch();
    const key = route.request().headers()["idempotency-key"]!;
    replies.push({key,id:(await response.json()).job_id,status:response.status()});
    if (replies.length === 1) await route.abort("failed");
    else await route.fulfill({response});
  });
  await page.locator("#up-file").setInputFiles([s.files.contract_long,s.files.contract,s.files.invoice]);
  await page.locator("#up-schema").selectOption("purchase_contract");
  await page.getByRole("combobox",{name:"Extraction template for invoice.pdf"}).selectOption("vat_invoice");
  await page.getByRole("button",{name:"Submit",exact:true}).click();
  const queue = page.getByTestId("upload-queue");
  const recovery = queue.locator(".batch-recovery");
  const invoice = queue.locator("tbody tr").filter({hasText:"invoice.pdf"});
  await expect(invoice.locator(".status")).toHaveAttribute("data-value","succeeded");
  await expect(recovery.getByRole("checkbox")).toHaveCount(2);
  await expect(recovery.getByRole("button",{name:"Rerun selected (0)"})).toBeDisabled();
  for (const box of await recovery.getByRole("checkbox").all()) await box.check();
  const dir = resolve(OUT,"../../phase-30/web");
  mkdirSync(dir,{recursive:true});
  await page.getByRole("button",{name:"中文"}).click();
  await recovery.evaluate(el=>el.scrollIntoView({block:"center"}));
  await page.screenshot({path:resolve(dir,"recovery-zh.png")});
  await page.getByRole("button",{name:"English"}).click();
  const confirm = async () => {
    await recovery.getByRole("button",{name:"Rerun selected (2)"}).click();
    await page.getByRole("dialog").getByRole("button",{name:"Confirm"}).click();
  };
  await confirm();
  await expect(queue.getByRole("alert")).toBeVisible();
  await expect(queue).toContainText("reuse its request key");
  expect(replies).toHaveLength(1);
  await confirm();
  await expect(recovery).toHaveCount(0);
  await expect(queue.locator("tbody .status[data-value=succeeded]")).toHaveCount(3);
  expect(replies.map(r=>r.status)).toEqual([202,200,202]);
  expect(replies[0]).toMatchObject({id:replies[1]!.id,key:replies[1]!.key});
  expect(replies[1]!.key).not.toBe(replies[2]!.key);
  expect(original).toHaveLength(3);
  await expect(invoice.locator("code.mono")).toHaveText(original[2]!);
  for (const i of [0,1]) {
    const row = queue.locator("tbody tr").nth(i);
    await expect(row.locator("code.mono")).toHaveText(replies[i+1]!.id);
    await row.locator(".recovery-history summary").click();
    await expect(row.locator(".recovery-history a")).toHaveAttribute("href",new RegExp(original[i]!+"/timeline"));
    const result = await api<{fields:{name:string}[]}>(s.keys.operator,"GET",`/api/v1/jobs/${replies[i+1]!.id}/result`);
    expect(result.fields.some(f=>f.name==="contract_no")).toBeTruthy();
  }
});

test("saved batch survives sign-in and recovers only the cancelled document",async ({page})=>{
  const s=state();
  await login(page,s.keys.operator);
  await page.locator("nav a",{hasText:"Import"}).click();
  let parent="";
  page.on("response",async response=>{
    if (parent || new URL(response.url()).pathname!=="/api/v1/jobs" || response.request().method()!=="POST") return;
    parent=(await response.json()).job_id;
    await api(s.keys.operator,"POST",`/api/v1/jobs/${parent}/cancel`);
  });
  await page.locator("#up-file").setInputFiles([s.files.contract_long,s.files.invoice]);
  await page.getByRole("button",{name:"Submit",exact:true}).click();
  const queue=page.getByTestId("upload-queue");
  await expect(queue.locator("tbody .status[data-value=cancelled]")).toHaveCount(1);
  await expect(queue.locator("tbody .status[data-value=succeeded]")).toHaveCount(1);
  await queue.getByRole("link",{name:/Open batch/}).click();
  await expect(page.locator(".batch-summary")).toBeVisible();
  const link=page.url();
  expect(link).toMatch(/#\/jobs\/batch\/batch_[0-9a-f]{32}$/);
  const prior = await api<{job_id:string}>(s.keys.operator,"POST",`/api/v1/jobs/${parent}/rerun`);
  await api(s.keys.operator,"POST",`/api/v1/jobs/${prior.job_id}/cancel`);
  await page.locator("nav a",{hasText:"Import"}).click();
  await expect(queue.locator("tbody tr").first().locator("code.mono")).toHaveText(prior.job_id);
  await queue.getByRole("link",{name:/Open batch/}).click();
  await expect(page).toHaveURL(link);
  await page.reload();
  await page.locator("#api-key").fill(s.keys.operator);
  await page.locator("form button[type=submit]").click();
  const table=page.locator("table.data tbody");
  await expect(table.locator("tr")).toHaveCount(2);
  const steps=page.locator(".batch-steps");
  await expect(steps.locator("tbody tr")).toHaveCount(2);
  const onlyProblems=steps.getByRole("checkbox",{name:/Issues and retries only/});
  await onlyProblems.check();
  await expect(steps.locator("tbody tr")).toHaveCount(1);
  await expect(steps.locator("tbody")).toContainText("contract_long.pdf");
  await onlyProblems.uncheck();
  await steps.getByRole("button",{name:"Hide steps"}).click();
  await expect(steps.locator("table")).toHaveCount(0);
  await steps.getByRole("button",{name:"Show steps"}).click();
  const recovery=page.locator(".batch-recovery");
  await recovery.getByRole("checkbox").check();
  await recovery.getByRole("button",{name:/Rerun selected/}).click();
  await page.getByRole("dialog").getByRole("button",{name:"Confirm"}).click();
  await expect(table.locator(".status[data-value=succeeded]")).toHaveCount(2);
  await expect(table).not.toContainText(parent);
  await page.getByRole("checkbox",{name:"Include previous runs"}).check();
  await expect(table.locator("tr")).toHaveCount(4);
  await expect(table).toContainText(prior.job_id);
  await expect(table).toContainText(parent);
  await page.getByRole("checkbox",{name:"Include previous runs"}).uncheck();
  await expect(table.locator("tr")).toHaveCount(2);
  const lookup=page.locator(".field-preview").filter({visible:true}).first();
  await lookup.locator(":scope > button").click();
  const body=lookup.locator(".batch-lookup");
  await body.locator("summary").click();
  await body.locator("fieldset button").click();
  await body.getByRole("button",{name:"Recognized text"}).click();
  const term=body.getByRole("searchbox");
  await term.fill("0");
  await body.getByRole("button",{name:"Search text"}).click();
  await expect(body.locator(".batch-answers article")).toHaveCount(2);
  const cards=body.locator(".source-card");
  const groups=body.locator(".batch-answers article");
  for(const i of [0,1]){
    const button=groups.nth(i).getByRole("button",{name:"Check image"}).first();
    await button.click();
    await expect(cards.nth(i).locator("svg polygon")).toBeVisible();
    await expect(cards.nth(i).locator("svg image")).toHaveAttribute("href",/^blob:/);
  }
  await expect(cards).toHaveCount(2);
  await expect(cards).toContainText([/\.pdf/,/\.pdf/]);
  await expect(body.getByRole("button",{name:"Check image"}).first()).toBeDisabled();
  const secondBox=await cards.last().locator("svg").getAttribute("viewBox");
  await cards.first().getByRole("button",{name:"Show full page"}).click();
  await expect(cards.last().locator("svg")).toHaveAttribute("viewBox",secondBox!);
  await cards.first().getByRole("button",{name:"Remove from comparison"}).click();
  await expect(cards).toHaveCount(1);
  await expect(cards.first().locator("svg")).toHaveAttribute("viewBox",secondBox!);
  await term.fill("different");
  await expect(cards).toHaveCount(0);
  await expect(body.locator(".batch-answers")).toHaveCount(0);
  await lookup.locator(":scope > button").click();
  await page.getByRole("button",{name:"Select all results"}).click();
  await expect(page.locator(".batch-export-bar")).toBeVisible();
  await page.getByRole("button",{name:"中文"}).click();
  const dir=resolve(OUT,"../../phase-31/web");
  mkdirSync(dir,{recursive:true});
  await page.screenshot({path:resolve(dir,"saved-batch-zh.png")});
  await page.getByRole("button",{name:"English"}).click();
  await page.getByRole("link",{name:"All jobs",exact:true}).click();
  await table.locator("tr").filter({hasText:parent}).getByRole("link",{name:/Open batch/}).click();
  await expect(page).toHaveURL(link);
  await expect(table.locator("tr")).toHaveCount(2);
  await table.getByRole("link",{name:"invoice.pdf"}).click();
  await page.getByRole("button",{name:/Switch batch file · invoice.pdf/}).click();
  const dialog=page.getByRole("dialog",{name:"Open batch"});
  await expect(dialog.locator(".batch-file-row")).toHaveCount(2);
  await expect(dialog.locator('[aria-current="page"]')).toHaveText("invoice.pdf");
  await dialog.getByRole("link",{name:"contract_long.pdf"}).click();
  await expect(page.getByRole("button",{name:/Switch batch file · contract_long.pdf/})).toBeVisible();
  await page.getByRole("button",{name:"中文"}).click();
  await expect(page.locator(".wb-canvas img").first()).toBeVisible();
  await page.locator(".batch-switch").click();
  await expect(page.locator(".batch-file-row")).toHaveCount(2);
  await page.screenshot({path:resolve(dir,"switch-zh.png")});
  await page.locator(".batch-dialog header a").click();
  await expect(page).toHaveURL(link);
});

test("source loupe follows amount evidence without changing a review decision",async ({page})=>{
  const s=state();
  const job=await uploadJob(s.keys.operator,s.files.contract_conflict,{schema:{template:"purchase_contract"}});
  expect(await waitJob(s.keys.operator,job)).toBe("succeeded");
  await login(page,s.keys.reviewer);
  await page.goto(`${s.base}/app/#/jobs/${job}/reviews`);
  await page.getByRole("button",{name:"amount",exact:true}).click();
  const panel=page.locator(".review-panel");
  await panel.getByRole("button",{name:"Load evidence"}).click();
  await panel.getByRole("button",{name:"Page 4",exact:true}).click();
  const toggle=page.getByRole("button",{name:"Source loupe",exact:true});
  const lens=page.locator(".evidence-lens");
  // Selecting a conflicting source opens the loupe automatically.
  await expect(toggle).toHaveAttribute("aria-pressed","true");
  await expect(lens).toBeInViewport();
  await toggle.click();
  await expect(toggle).toHaveAttribute("aria-pressed","false");
  await expect(lens).toHaveCount(0);
  await toggle.click();
  await expect(lens).toBeInViewport();
  await expect(lens.locator("code")).toContainText("18,600.00");
  const pixels=()=>lens.locator("canvas").evaluate((c:HTMLCanvasElement)=>c.toDataURL().slice(-400));
  const fourth=await pixels();
  await page.getByRole("button",{name:"Rotate 90°"}).click();
  expect(await pixels()).toEqual(fourth);
  await panel.getByRole("button",{name:"Page 1",exact:true}).first().click();
  await expect(lens).toContainText("Page 1");
  await expect(lens.locator("code")).not.toContainText("18,600.00");
  expect(await pixels()).not.toEqual(fourth);
  const w=await lens.locator("canvas").evaluate((c:HTMLCanvasElement)=>c.width);
  await lens.getByRole("button",{name:"Zoom further"}).click();
  expect(await lens.locator("canvas").evaluate((c:HTMLCanvasElement)=>c.width)).toBeGreaterThan(w);
  await lens.getByRole("button",{name:"Show full region"}).click();
  for(let i=0;i<3;i++) await page.getByRole("button",{name:"Rotate 90°"}).click();
  await panel.getByRole("button",{name:"Page 4",exact:true}).click();
  await expect(lens.locator("code")).toContainText("18,600.00");
  await page.getByRole("button",{name:"中文"}).click();
  await expect.poll(()=>lens.locator(".lens-pixels").evaluate(el=>el.scrollWidth-el.clientWidth)).toBe(0);
  const dir=resolve(OUT,"../../phase-32/web");
  mkdirSync(dir,{recursive:true});
  await page.screenshot({path:resolve(dir,"amount-loupe-zh.png")});
  await lens.locator(".icon-button").click();
  await expect(lens).toHaveCount(0);
  await page.getByRole("button",{name:"English"}).click();
  await expect(panel.getByLabel("Corrected value")).toHaveValue("");
});

test("same page OCR measurements retain numbers, layouts and local scoring",async({page})=>{
  await login(page,state().keys.admin);
  await page.locator("nav a",{hasText:"Benchmarks"}).click();
  const receipts=page.locator(".receipt-study");
  await expect(receipts).toContainText("27 / 31");
  await receipts.locator("summary").click();
  await expect(receipts.locator('[data-wrong=true]')).toHaveCount(4);
  const pdf=page.waitForEvent("download");
  await receipts.getByRole("link",{name:"receipt-0.pdf"}).click();
  expect(readFileSync(await (await pdf).path())).toEqual(readFileSync(resolve("src/assets/eval/receipt-0.pdf")));
  await receipts.locator("summary").click();
  const panel=page.locator(".paired-ocr").first();
  await expect(panel.locator("tbody tr")).toHaveCount(4);
  await expect(panel.locator('[data-kind=missing]')).toContainText("135788.40");
  await panel.getByRole("button",{name:"300 DPI"}).click();
  await expect(panel.locator('[data-kind=missing]')).toHaveCount(0);
  await panel.locator(".paired-image summary").click();
  const source=page.waitForEvent("download");
  await panel.getByRole("link",{name:"Download source PDF"}).click();
  expect(readFileSync(await (await source).path())).toEqual(readFileSync(resolve("src/assets/eval/p2.pdf")));
  await panel.getByRole("button",{name:"100%",exact:true}).click();
  await expect.poll(()=>panel.locator(".raster-scroll img").evaluate((el:HTMLImageElement)=>el.naturalWidth)).toBe(2480);
  await panel.locator(".paired-image summary").click();
  await panel.getByRole("combobox").selectOption("3");
  await expect(panel).toContainText("16/16");
  await expect(panel).toContainText("No native cells returned");
  await panel.locator(".tile-study summary").click();
  await panel.locator(".tile-study").getByRole("button",{name:/Tables 7/}).click();
  await expect(panel.locator(".tile-study pre")).toContainText("4,105.28");
  await expect(panel.locator(".tile-line")).toHaveCount(1);
  await expect(panel.locator(".tile-study")).toContainText("318/342");
  await panel.locator(".tile-study summary").click();
  await panel.locator(".score-local summary").click();
  await panel.getByRole("textbox",{name:"Ground truth"}).fill("001 001 1.00");
  await panel.getByRole("textbox",{name:"OCR output"}).fill("001 1.0");
  await panel.getByRole("button",{name:"Score",exact:true}).click();
  await expect(panel.locator(".score-local")).toContainText("001 · 1.00");
  await panel.getByRole("button",{name:"Clear",exact:true}).click();
  await expect(panel.locator(".score-local .ocr-diff")).toHaveCount(0);
  await panel.locator(".score-local summary").click();
  await panel.getByRole("combobox").selectOption("1");
  await panel.getByRole("button",{name:"200 DPI"}).click();
  await page.getByRole("button",{name:"中文"}).click();
  await page.locator("main h1").evaluate(e=>e.scrollIntoView());
  const dir=resolve(OUT,"../../phase-38/web");
  mkdirSync(dir,{recursive:true});
  await page.screenshot({path:resolve(dir,"paired-zh.png")});
});

test("batch link focuses a scoped OCR page retry and its committed receipts",async({page})=>{
  const s=state();
  const batch="retry-recovery-48";
  const job=await uploadJob(s.keys.operator,s.files.retry_contract!,{native_text:"off",schema:{template:"purchase_contract"}},batch);
  const peer=await uploadJob(s.keys.operator,s.files.contract,{},batch);
  for(const id of [job,peer])expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  const info=await api<{batch_id:string}>(s.keys.operator,"GET",`/api/v1/jobs/${job}`);
  await login(page,s.keys.operator);
  await page.goto(`${s.base}/app/#/jobs/batch/${info.batch_id}`);
  const steps=page.locator(".batch-steps");
  const retry=steps.locator("a.step-run",{hasText:"Retry"});
  await expect(retry).toHaveCount(1);
  await expect(retry).toHaveAttribute("href",/recognize%23r2%3Apages%3A1\/1$/);
  await retry.click();
  const detail=page.locator('details[data-node="recognize#r2:pages:1"]');
  await expect(detail).toHaveAttribute("open","");
  const card=detail.locator(".retry-summary");
  await expect(card).toContainText("Temporarily unavailable");
  await expect(card).toContainText("Recovered");
  await expect(card).toContainText("5 / 5");
  await expect(card).toContainText("Dispatch receipts 1");
  await expect(card.locator(".retry-row")).toHaveCount(1);
  await card.getByRole("button",{name:"Page 2"}).click();
  await expect(page.locator(".wb-canvas img")).toHaveAttribute("alt","Page 2");
  await page.getByRole("button",{name:"中文"}).click();
  await expect(card).toContainText("已恢复");
  const dir=resolve(OUT,"../../phase-48/web");
  mkdirSync(dir,{recursive:true});
  await detail.evaluate(el=>el.scrollIntoView({block:"start"}));
  await page.screenshot({path:resolve(dir,"retry-zh.png")});
  await page.locator(".retry-link").click();
  await expect(detail.locator("summary").first()).toBeFocused();
  await expect(detail.locator(".step-links")).toHaveCount(2);
});

test("paired OCR import pins MinerU and GLM-OCR across the entire queue",async({page})=>{
  const s=state();
  await login(page,s.keys.operator);
  await page.route("**/api/v1/engines",route=>route.fulfill({json:{engines:
    ["E09","E01","E02"].map((id,i)=>({id,name:["Tesseract","MinerU","GLM-OCR"][i],
      enabled_in_profile:true,dispatchable:true,provider_loaded:true,default:i===0,kind:i?"http_external":"local"}))}}));
  await page.locator("nav a",{hasText:"Import"}).click();
  await page.locator("#up-file").setInputFiles([s.files.contract,s.files.invoice]);
  await page.locator("#up-layer").selectOption("auto");
  await page.locator("#up-engine").selectOption("pair");
  await expect(page.locator("#up-layer")).toBeDisabled();
  await expect(page.locator("#up-layer")).toHaveValue("off");
  await page.locator("#up-dpi").selectOption("120");
  await page.locator("#up-engine").selectOption("E09");
  await expect(page.locator("#up-layer")).toHaveValue("auto");
  await expect(page.locator("#up-dpi")).toHaveValue("auto");
  await page.locator("#up-engine").selectOption("pair");
  await expect(page.locator("#up-dpi")).toHaveValue("120");
  await expect(page.locator("#up-mode")).toHaveValue("accurate");
  await expect(page.locator("#up-mode")).toBeDisabled();
  await expect(page.getByText(/Approved single-page synthetic/)).toBeVisible();
  const bodies:string[]=[];
  await page.route(url=>url.pathname==="/api/v1/jobs",async route=>{
    if(route.request().method()!=="POST")return route.continue();
    bodies.push(route.request().postDataBuffer()!.toString());
    await route.fulfill({status:422,json:{code:"ENGINE_NOT_IN_PROFILE"}});
  });
  await page.getByRole("button",{name:"Submit",exact:true}).click();
  await expect.poll(()=>bodies.length).toBe(2);
  for(const body of bodies){
    expect(body).toContain('"engines":["E01","E02"]');
    expect(body).toContain('"native_text":"off"');
    expect(body).toContain('"dpi":120');
    expect(body).toContain('"mode":"accurate"');
  }
  await expect(page.getByTestId("upload-queue").getByText("ENGINE_NOT_IN_PROFILE")).toHaveCount(2);
});

test("equal page counts still flag swapped invoice units on aligned lines",async ({page})=>{
  const s=state();
  const id=await uploadJob(s.keys.operator,s.files.hybrid_multi,{native_text:"auto",engines:["FIXTURE"],repair:"off"});
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  await login(page,s.keys.operator);
  await page.route(url=>url.pathname==="/api/v1/jobs/"+id+"/result",async route=>{
    const response=await route.fetch();
    const data=await response.json();
    const counters=new Map<string,number>();
    for(const c of data.document.candidates){
      if(c.granularity!=="line")continue;
      const i=counters.get(c.engine_id)??0;
      counters.set(c.engine_id,i+1);
      c.text=i>1?"Other line":(i===0?"Deposit ":"Balance ")+
        ((i===0)===(c.engine_id==="FIXTURE")?"100万元":"100元");
    }
    await route.fulfill({response,json:data});
  });
  await page.goto(s.base+"/app/#/jobs/"+id+"/timeline");
  const stage=page.locator('details[data-node="reconcile"]').last();
  if(!await stage.evaluate(el=>el.hasAttribute("open")))await stage.locator(":scope > summary").click();
  const panel=stage.locator(".line-readings");
  const summary=panel.locator(".page-numbers summary");
  await expect(summary).toContainText("0 count differences");
  await expect(summary).toContainText("Aligned lines with numeric changes · 2");
  await panel.getByRole("button",{name:/Numbers differ/}).click();
  const rows=panel.locator(':scope > article[data-kind="numbers"]');
  await expect(rows).toHaveCount(2);
  await expect(rows.first().locator("mark").filter({hasText:"万"})).toBeVisible();
  await rows.first().getByRole("button").filter({hasText:"100万元"}).click();
  await expect(page.locator("polygon[data-evidence]").first()).toBeVisible();
});

test("repeated numeric discrepancies step through the matching source lines",async ({page})=>{
  const s=state();
  const id=await uploadJob(s.keys.operator,s.files.hybrid_multi,{native_text:"auto",engines:["FIXTURE"],repair:"off"});
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  await login(page,s.keys.operator);
  let spanningId="";
  await page.route(url=>url.pathname==="/api/v1/jobs/"+id+"/result",async route=>{
    const response=await route.fetch();
    const data=await response.json();
    const lines=data.document.candidates.filter((c:{engine_id:string;granularity:string})=>
      c.engine_id==="FIXTURE"&&c.granularity==="line");
    // The first line is shared by two regions, but still has its original line polygon.
    const atoms=data.document.pages[0].atoms.filter((a:{kind:string})=>a.kind==="line");
    const other=atoms.find((a:{candidate_ids:string[]})=>!a.candidate_ids.includes(lines[0].candidate_id));
    spanningId=lines[0].candidate_id;
    other.candidate_ids.push(spanningId);
    lines[0].text="Deposit 772230";
    lines[1].text="Balance 772230";
    await route.fulfill({response,json:data});
  });
  await page.goto(s.base+"/app/#/jobs/"+id+"/timeline");
  const stage=page.locator('details[data-node="reconcile"]').last();
  if(!await stage.evaluate(el=>el.hasAttribute("open")))await stage.locator(":scope > summary").click();
  const compare=stage.locator(".page-numbers");
  await compare.locator("summary").click();
  const source=compare.locator(".number-source").filter({hasText:"772230"});
  await expect(source).toContainText("Deposit");
  await expect(source).toContainText("Spans regions");
  await source.getByRole("button").filter({hasText:"Deposit"}).click();
  const highlighted=page.locator("polygon[data-evidence]").first();
  await expect(highlighted).toBeVisible();
  expect(spanningId).toBeTruthy();
  await expect(highlighted).toHaveAttribute("data-evidence",spanningId);
  await expect(source.getByRole("button",{name:"Previous occurrence"})).toBeDisabled();
  await source.getByRole("button",{name:"Next occurrence"}).click();
  await expect(source).toContainText("Balance");
  await expect(highlighted).not.toHaveAttribute("data-evidence",spanningId);
  await expect(source.getByRole("button",{name:"Next occurrence"})).toBeDisabled();
  await expect(source.getByRole("status")).toHaveText("2 / 2");
  await expect(page.locator("polygon[data-evidence]").first()).toBeVisible();
  await source.getByRole("button",{name:"Previous occurrence"}).click();
  await expect(source).toContainText("Deposit");
});

test("projection distinguishes failed, skipped, blank and paragraph pages", async ({ page }) => {
  const s = state();
  const job = await uploadJob(s.keys.operator, s.files.contract, { schema: { template: "purchase_contract" } });
  expect(await waitJob(s.keys.operator, job)).toBe("succeeded");
  await login(page, s.keys.operator);
  let mode = 0;
  await page.route(url => url.pathname.endsWith("/projections"), route => route.fulfill({ json: {
    manifest: {
      warnings: [],
      failed_pages: mode === 0 ? [{ index: 0, reason: "OCR_TIMEOUT" }] : [],
      skipped_pages: mode === 1 || mode === 2 ? [{ index: 0, reason: mode === 1 ? "not_processed" : "out_of_range" }] : [],
      blank_pages: mode === 3 ? [0] : [],
      localization_coverage: { by_page: { 0: { granularity: mode === 5 ? "block" : null, localized_fraction: null } } },
    },
    pages: mode < 3 ? [] : [{ tables: {}, grounding: mode === 5 ? [{ kind: "block", atom_id: "b1", text: "Paragraph content" }] : [] }],
  } }));
  await page.goto(s.base + "/app/#/jobs/" + job);
  await page.getByRole("tab", { name: "Parsed page" }).click();
  const panel = page.locator(".parsed-page");
  await expect(panel).toContainText("Page 1 failed (OCR_TIMEOUT)");
  for (const message of ["Page 1 was not processed", "Page 1 is out of range", "Page 1 was classified as blank", "Page 1 has no regions", "Block · b1"]) {
    mode++;
    await panel.locator("select").first().selectOption(mode % 2 ? "word" : "line");
    await expect(panel).toContainText(message);
  }
});

test("document evidence retains the query across pages and follows linked figures",async ({page})=>{
  const s=state();
  const id=await uploadJob(s.keys.operator,s.files.contract_long,{schema:{template:"purchase_contract"}});
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  await login(page,s.keys.operator);
  await page.route(url=>url.pathname==="/api/v1/jobs/"+id+"/result",async route=>{
    const response=await route.fetch();
    const data=await response.json();
    for(const index of [0,1]){
      const atoms=data.document.pages[index].atoms;
      const a=atoms.find((x:{kind:string;polygon:unknown})=>x.kind==="line"&&x.polygon);
      atoms.push({...a,atom_id:"clue"+index,text:"Payment 773344",parent_id:null,localization:"native"});
      atoms.push({...a,atom_id:"seal"+index,kind:"stamp",text:index?"模拟样章\n测试专用":"",parent_id:null,localization:"native"});
      if(index===1){
        atoms.push({...a,atom_id:"diagram",attributes:{chart:true},kind:"figure",text:"",parent_id:null,localization:"estimated"});
        atoms.push({...a,atom_id:"title",kind:"caption",text:"Diagram 2",parent_id:"diagram",localization:"native"});
      }
    }
    await route.fulfill({response,json:data});
  });
  await page.goto(s.base+"/app/#/jobs/"+id);
  await page.getByRole("tab",{name:"Parsed page"}).click();
  const panel=page.locator(".doc-evidence");
  const search=panel.getByRole("searchbox");
  await search.fill("773344");
  await expect(panel.locator("li")).toHaveCount(2);
  await panel.locator("li button").last().click();
  await expect(page.locator('polygon[data-evidence="clue1"]').first()).toBeVisible();
  await expect(search).toHaveValue("773344");
  await search.fill("Diagram 2");
  await panel.getByRole("button",{name:"Visual regions"}).click();
  await panel.getByRole("button",{name:"Charts and captions"}).click();
  await expect(panel.locator("li")).toHaveCount(1);
  await expect(panel).toContainText("Check values and units");
  await panel.getByRole("button",{name:/Locate linked figure/}).click();
  await expect(page.locator('polygon[data-evidence="diagram"]').first()).toBeVisible();
  await search.clear();
  await panel.getByRole("button",{name:"Stamp review"}).click();
  await expect(panel.locator("li")).toHaveCount(2);
  await expect(panel).toContainText("Region only");
  await search.fill("样章测试");
  await expect(panel.locator("li")).toHaveCount(1);
  await panel.getByRole("button",{name:/Stamp OCR candidate/}).click();
  await expect(page.locator('polygon[data-evidence="seal1"]').first()).toBeVisible();
});

test("OCR cross-check opens the current revision source for the digit discrepancy",async({page})=>{
  const s=state();
  const job=await uploadJob(s.keys.operator,s.files.contract);
  expect(await waitJob(s.keys.operator,job)).toBe("succeeded");
  const result=await api<{document_id:string;revision:number;document:{pages:{atoms:{atom_id:string;kind:string;text:string;polygon:unknown}[]}[]}}>(
    s.keys.operator,"GET","/api/v1/jobs/"+job+"/result");
  const atom=result.document.pages[0]!.atoms.find(a=>a.kind==="line"&&a.polygon)!;
  const root="/api/v1/documents/"+result.document_id;
  const base={revision:result.revision},other={revision:result.revision+1};
  await login(page,s.keys.operator);
  await page.route(u=>u.pathname===root+"/inspect",route=>route.fulfill({json:{revisions:[base,{revision:other.revision+1},{...other,job_id:"job_other"}]}}));
  await page.route(u=>u.pathname===root+"/compare",route=>route.fulfill({json:{
    document_id:result.document_id,base,other,field_changes:[],readings:{base:[{id:"E04"}],other:[{id:"E01"}],
      counts:{same:1,different:0,only_base:0,only_other:0,empty:0},
      unresolved:[{base:"amount",other:"amount",reason:"conflict"}],
      field_review:[{base:"amount",other:"amount",status:"unit"}],
      crosscheck:{status:"compared",counts:{digits:1},omitted:0,pages:[{
        page_index:0,engines:[["E04"],["E01"]],status:"digits",
        base:{atom_id:atom.atom_id,excerpt:atom.text},other:{atom_id:"other",excerpt:"Alternative 2305"},
        region_gaps:[{side:"base",atom_id:atom.atom_id,excerpt:"Renewal clause",clipped:false},
          {side:"other",atom_id:atom.atom_id,excerpt:"Special terms",clipped:true}],
        cny_review:{limited:false,rows:[{cue:"fee",status:"single",
          base:{atom_id:atom.atom_id,context:"服务费用",quote:"人民币伍某元整（￥50000元）",check:"unreadable"},
          other:{atom_id:"other",context:"服务费用",quote:"人民币伍万元整（￥50000元）",check:"match"},
        }]},
        number_diffs:[
          {alignment:"single",base:null,other:{stamp_context:true,atom_id:"other",before:"Alternative ",number:"2305",after:""}},
          {alignment:"region",symbols:["rate"],base:{atom_id:atom.atom_id,before:"Tax ",number:"13%",after:""},
           other:{atom_id:"second",before:"Tax ",number:"13",after:""}},
          {alignment:"order",money:true,symbols:["scale"],base:{atom_id:atom.atom_id,before:"合同总额 ",number:"100",after:"元"},
           other:{atom_id:"third",before:"合同总额 ",number:"100",after:"万元"}},
        ],number_limited:true,
      }]},
    },
  }}));
  await page.goto(s.base+"/app/#/jobs/"+job);
  await page.getByRole("tab",{name:"Revisions"}).click();
  const check=page.locator(".ocr-cross");
  await check.locator("summary").click();
  await expect(check).toContainText("Alternative 2305");
  await expect(check.locator(".region-review")).toContainText("Special terms…");
  await expect(check.getByRole("link",{name:/Locate one-sided reading 2/})).toHaveAttribute("href",
    "#/jobs/job_other/source/"+other.revision+"/0/"+encodeURIComponent(atom.atom_id));
  await check.getByRole("button",{name:"Locate one-sided reading 1"}).click();
  await expect(page.locator('polygon[data-evidence="'+atom.atom_id+'"]').first()).toBeVisible();
  await page.getByRole("tab",{name:"Revisions"}).click();
  if(await check.locator("details").getAttribute("open")===null)await check.locator("summary").click();
  await expect(check.locator("mark")).toHaveText(["人民币伍某元整（￥50000元）","人民币伍万元整（￥50000元）","2305","13%","13","100","100"]);
  await expect(check).toContainText("Amount scale differs");
  await expect(check).toContainText("100万元");
  await expect(check.locator(".money-review")).toContainText("Same figures, one matching written amount");
  await expect(check.locator(".money-review")).toContainText("Written amount unreadable");
  await expect(check.getByRole("button",{name:"Locate amount 1"})).toBeVisible();
  await expect(check).toContainText("No aligned number here");
  await expect(check).toContainText("Overlapping text regions");
  await expect(check).toContainText("Percent or per mille differs");
  await expect(check).toContainText("Text box center falls inside a stamp region");
  await expect(check).toContainText("Check the full page");
  await expect(check.getByRole("button",{name:"Locate number difference 1"})).toHaveCount(0);
  await expect(page.locator(".pending-review li")).toContainText("Conflicting candidates");
  await page.locator(".matching-review summary").click();
  await expect(page.locator(".matching-review")).toContainText("Type, unit or currency mismatch");
  // Simulate a stale server response for a different revision pair.
  const select=page.locator(".revision-choice select");
  await select.selectOption(String(other.revision+1));
  await expect(page.getByText(/comparison does not match/i)).toBeVisible();
  await expect(check).toHaveCount(0);
  await select.selectOption(String(other.revision));
  await check.locator("summary").click();
  await check.getByRole("button",{name:"Locate number difference 2"}).click();
  await expect(page.locator('polygon[data-evidence="'+atom.atom_id+'"]').first()).toBeVisible();
  await page.getByRole("tab",{name:"Revisions"}).click();
  if(await check.locator("details").getAttribute("open")===null)await check.locator("summary").click();
  await check.getByRole("button",{name:"Locate in current revision"}).click();
  await expect(page.locator('polygon[data-evidence="'+atom.atom_id+'"]').first()).toBeVisible();
});

test("table review keeps the unit column after an absent middle cell",async({page})=>{
  const s=state();
  const job=await uploadJob(s.keys.operator,s.files.table);
  expect(await waitJob(s.keys.operator,job)).toBe("succeeded");
  await login(page,s.keys.operator);
  await page.route(u=>u.pathname==="/api/v1/jobs/"+job+"/result",async route=>{
    const response=await route.fetch();
    const data=await response.json();
    const first=data.document.pages[0];
    first.atoms=first.atoms.filter((a:{kind:string;attributes:{row:number;col:number}})=>
      !(a.kind==="cell"&&a.attributes.row===1&&a.attributes.col===1));
    await route.fulfill({response,json:data});
  });
  await page.goto(s.base+"/app/#/jobs/"+job);
  await page.getByRole("tab",{name:"Tables"}).click();
  const row=page.locator("table[data-table] tbody tr").nth(1);
  await expect(row.locator("td")).toHaveCount(3);
  await expect(row.locator("td").nth(1)).toContainText("Missing cell");
  await row.locator("td").nth(2).getByRole("button").click();
  await expect(page.locator(".grid-context")).toContainText("Row 2 · Column 3");
  await expect(page.locator(".grid-context button")).toHaveCount(2);
});

test("batch OCR resumes an uncertain submission and retries comparisons without duplicate jobs",async({page})=>{
  const s=state();
  await login(page,s.keys.operator);
  const batch="batch_"+"2".repeat(32);
  const jobs=["a","b"].map(n=>({job_id:"job_"+n,document_id:"doc_"+n,filename:n+".pdf",profile:"cpu",
    result_revision:2,status:"succeeded",created_at:new Date().toISOString(),updated_at:new Date().toISOString()}));
  const keys:string[]=[];
  const order:string[]=[];
  let fail=true;
  let finishFirst!:()=>void;
  const holdFirst=new Promise<void>(resolve=>{finishFirst=resolve;});
  await page.route(u=>u.pathname==="/api/v1/jobs"&&u.searchParams.get("batch_id")===batch,
    r=>r.fulfill({json:{jobs,next_cursor:null}}));
  for(const job of jobs){
    const url="/api/v1/jobs/"+job.job_id;
    await page.route(u=>u.pathname===url+"/result"&&u.searchParams.get("projection")==="local_ocr",
      r=>r.fulfill({json:{...job,revision:2,pages:1,local_ocr:{configured:"PP-OCRv5",targets:[{id:"E01",name:"MinerU"}]}}}));
    await page.route(u=>u.pathname===url+"/local-ocr",async r=>{
      keys.push(r.request().headers()["idempotency-key"]!);
      order.push(job.job_id);
      if(keys.length===1)return r.abort();
      return r.fulfill({json:{job_id:job.job_id+"_next",rerun_of:job.job_id}});
    });
    await page.route(u=>u.pathname===url+"_next",async r=>{
      if(job.job_id==="job_a")await holdFirst;
      order.push("finished_"+job.job_id);
      return r.fulfill({json:{...job,job_id:job.job_id+"_next",result_revision:3}});
    });
    await page.route(u=>u.pathname==="/api/v1/documents/"+job.document_id+"/compare",r=>{
      if(fail){fail=false;return r.abort();}
      return r.fulfill({json:{document_id:job.document_id,base:{revision:2},other:{revision:3},
        readings:{crosscheck:{status:"compared",counts:{digits:1}}}}});
    });
  }
  await page.goto(s.base+"/app/#/jobs/batch/"+batch);
  const panel=page.locator(".batch-reread");
  await panel.locator("summary").click();
  await panel.getByText("Select up to 20 files").click();
  await panel.getByText("Check available engines").click();
  await panel.getByText(/Start rereading/).click();
  await expect(panel).toContainText("Further submissions paused");
  expect(order).toEqual(["job_a"]);
  await panel.getByText(/Resume checks/).click();
  await expect.poll(()=>keys.length).toBe(2);
  await panel.getByText("Stop after current file").click();
  finishFirst();
  await expect(panel).toContainText("Retry comparison");
  expect(keys).toHaveLength(2);
  await expect(panel.locator("progress")).toHaveAttribute("value","1");
  await panel.getByText(/Resume checks/).click();
  await expect(panel.getByText(/Different pages/)).toHaveCount(2);
  expect(keys[0]).toBeTruthy();
  expect(keys[0]).toBe(keys[1]);
  expect(keys[2]).not.toBe(keys[1]);
  expect(order.indexOf("finished_job_a")).toBeLessThan(order.indexOf("job_b"));
  await expect(panel.locator("progress")).toHaveAttribute("value","2");
  expect(keys).toHaveLength(3);
  await expect(panel.locator("li a").first()).toHaveAttribute("href","#/jobs/job_a_next/revisions/2");
});

test("batch OCR recovers after a lost response and refresh only after verification",async({page})=>{
  const s=state();
  await login(page,s.keys.operator);
  const batch="batch_"+"3".repeat(32);
  const jobs=["a","b"].map(n=>({batch_id:batch,job_id:"job_"+n,document_id:"doc_"+n,filename:n+".pdf",
    profile:"cpu",result_revision:2,status:"succeeded",created_at:new Date().toISOString(),updated_at:new Date().toISOString()}));
  const posts:string[]=[];
  let acceptedKey="",stale=true;
  await page.route(u=>u.pathname==="/api/v1/jobs"&&u.searchParams.get("batch_id")===batch,
    r=>r.fulfill({json:{jobs,next_cursor:null}}));
  for(const job of jobs){
    const url="/api/v1/jobs/"+job.job_id;
    const next=job.job_id+"_next";
    await page.route(u=>u.pathname===url,r=>r.fulfill({json:job}));
    await page.route(u=>u.pathname===url+"/result",r=>{
      const known=acceptedKey&&r.request().headers()["idempotency-key"]===acceptedKey;
      return r.fulfill({json:{...job,revision:2,pages:1,
        accepted:known?{job_id:next,engine:"E01"}:undefined,
        local_ocr:{configured:"PP-OCRv5",targets:known?[]:[{id:"E01",name:"MinerU"}]}}});
    });
    await page.route(u=>u.pathname===url+"/local-ocr",r=>{
      posts.push(job.job_id);
      if(posts.length===1){
        acceptedKey=r.request().headers()["idempotency-key"]!;
        return r.abort();
      }
      return r.fulfill({json:{job_id:next,rerun_of:job.job_id}});
    });
    await page.route(u=>u.pathname===url+"_next",r=>r.fulfill({json:{...job,job_id:next,
      batch_id:stale?"wrong":batch,result_revision:3}}));
    await page.route(u=>u.pathname==="/api/v1/documents/"+job.document_id+"/compare",r=>
      r.fulfill({json:{document_id:job.document_id,base:{revision:2},other:{revision:3},
        readings:{crosscheck:{status:"compared",counts:{digits:1}}}}}));
  }
  await page.goto(s.base+"/app/#/jobs/batch/"+batch);
  const panel=page.locator(".batch-reread");
  await panel.locator("summary").click();
  await panel.getByText("Select up to 20 files").click();
  await panel.getByText("Check available engines").click();
  await panel.getByText(/Start rereading/).click();
  await expect(panel).toContainText("Further submissions paused");
  const stored=()=>page.evaluate(()=>Object.keys(sessionStorage).filter(k=>k.startsWith("ocr.queue.v1:"))
    .map(k=>sessionStorage.getItem(k)));
  expect(await stored()).toHaveLength(1);
  expect(JSON.stringify(await stored())).not.toContain(".pdf");
  await page.reload();
  await login(page,s.keys.operator);
  await page.getByText(/Recover batch OCR queue/).click();
  await panel.locator("summary").click();
  await panel.getByText("Verify submitted jobs").click();
  await expect(panel).toContainText("Could not verify");
  stale=false;
  await panel.getByText("Verify submitted jobs").click();
  await expect(panel.getByText(/Resume checks/)).toBeEnabled();
  expect(posts).toEqual(["job_a"]);
  await panel.getByText(/Resume checks/).click();
  await expect(panel.getByText(/Different pages/)).toHaveCount(2);
  expect(posts).toEqual(["job_a","job_b"]);
  expect(await stored()).toEqual([]);
});

test("OCR cross-check opens the displayed revision's grid cell when page digits match",async({page})=>{
  const s=state();
  const job=await uploadJob(s.keys.operator,s.files.table);
  expect(await waitJob(s.keys.operator,job)).toBe("succeeded");
  const result=await api<{document_id:string;revision:number;document:{pages:{atoms:{atom_id:string;parent_id:string;kind:string;polygon:unknown;attributes:{row:number;col:number}}[]}[]}}>(
    s.keys.operator,"GET","/api/v1/jobs/"+job+"/result");
  const cell=result.document.pages[0]!.atoms.find(a=>a.kind==="cell"&&a.polygon&&a.attributes.row===1&&a.attributes.col===1)!;
  const group=result.document.pages[0]!.atoms.find(a=>a.kind==="cell"&&a.polygon&&a.attributes.row===0&&a.attributes.col===1)!;
  const numeric=result.document.pages[0]!.atoms.find(a=>a.kind==="cell"&&a.polygon&&a.attributes.row===2&&a.attributes.col===1)!;
  const root="/api/v1/documents/"+result.document_id;
  const base={revision:result.revision},other={revision:result.revision+1};
  const hit={atom_id:cell.atom_id,table_id:cell.parent_id,text:"1d",localization:"estimated",clipped:false};
  await login(page,s.keys.operator);
  await page.route(u=>u.pathname===root+"/inspect",r=>r.fulfill({json:{revisions:[base,other]}}));
  await page.route(u=>u.pathname===root+"/compare",r=>r.fulfill({json:{
    document_id:result.document_id,base,other,field_changes:[],readings:{base:[{id:"E04"}],other:[{id:"E01"}],
      counts:{same:0,different:0,only_base:0,only_other:0,empty:0},
      crosscheck:{status:"compared",counts:{different:1},omitted:0,pages:[{
        page_index:0,engines:[["E04"],["E01"]],status:"different",base:null,other:null,
        table_review:{matched:8,changed:1,unverified:1,unpaired:2,context_count:1,
          context_diffs:[{row:2,col:1,row_span:1,col_span:1,
            base:{...hit,atom_id:numeric.atom_id,text:"120"},other:{...hit,atom_id:"other-number",text:"120"},
            header_path:[{row:0,col:1,base:{...hit,atom_id:group.atom_id,text:"2024"},other:null},
              {row:1,col:1,base:{...hit,text:"金额（元）"},other:null}],
            sources:[{kind:"column",row:0,col:1,base:{...hit,atom_id:group.atom_id,text:"2024"},other:{...hit,atom_id:"other-group",text:"2025"}},
              {kind:"column",row:1,col:1,base:{...hit,text:"金额（元）"},other:{...hit,text:"金额（万元）"}},
              {kind:"row",row:2,col:0,base:null,other:{...hit,atom_id:"other-row",text:"水费"}}]
          }],diffs:[{
          row:1,col:1,row_span:1,col_span:1,base:hit,other:{...hit,atom_id:"other-cell",text:"1"}
        }]}
      }]}
    }
  }}));
  await page.goto(s.base+"/app/#/jobs/"+job);
  await page.getByRole("tab",{name:"Revisions"}).click();
  const check=page.locator(".ocr-cross");
  await check.locator("summary").click();
  await expect(check).toContainText("Row 2 · Column 2");
  await expect(check).toContainText("Cells · same 8 · different 1 · unverified 1");
  await expect(check).toContainText("2 tables could not be aligned");
  await expect(check.locator(".ocr-cells mark")).toHaveText(["1d","1"]);
  const context=check.locator(".cell-context");
  await expect(context).toContainText("Matching numbers to verify · 1");
  await expect(context).toContainText("金额（万元）");
  await expect(context).toContainText("E01");
  await expect(context).toContainText("E04");
  await expect(context).not.toContainText("Check this row");
  await expect(context).toContainText("No verified reading");
  await expect(context.getByRole("button",{name:/Locate label/})).toHaveCount(2);
  await expect(context).toContainText("2025");
  await context.getByRole("button",{name:/Headings in this revision.*2024/}).click();
  await expect(page.locator('polygon[data-evidence="'+group.atom_id+'"]').first()).toBeVisible();
  await context.getByRole("button",{name:/Locate number.*120/}).click();
  await expect(page.locator('polygon[data-evidence="'+numeric.atom_id+'"]').first()).toBeVisible();
  await context.getByRole("button",{name:/Locate label.*Column heading.*Row 2/}).click();
  await expect(page.locator('polygon[data-evidence="'+cell.atom_id+'"]').first()).toBeVisible();
  await check.getByRole("button",{name:"Locate cell difference 1"}).click();
  await expect(page.locator('polygon[data-evidence="'+cell.atom_id+'"]').first()).toBeVisible();
});

test("OCR cross-check opens only the displayed revision's unresolved evidence",async({page})=>{
  const s=state();
  const job=await uploadJob(s.keys.operator,s.files.table);
  expect(await waitJob(s.keys.operator,job)).toBe("succeeded");
  const result=await api<{document_id:string;revision:number;document:{pages:{atoms:{atom_id:string;parent_id:string;kind:string;polygon:unknown;attributes:{row:number;col:number}}[]}[]}}>(
    s.keys.operator,"GET","/api/v1/jobs/"+job+"/result");
  const cell=result.document.pages[0]!.atoms.find(a=>a.kind==="cell"&&a.polygon&&a.attributes.row===1&&a.attributes.col===1)!;
  const root="/api/v1/documents/"+result.document_id;
  const base={revision:result.revision},other={revision:result.revision+1};
  await login(page,s.keys.operator);
  await page.route(u=>u.pathname===root+"/inspect",r=>r.fulfill({json:{revisions:[base,other]}}));
  await page.route(u=>u.pathname===root+"/compare",r=>r.fulfill({json:{
    document_id:result.document_id,base,other,field_changes:[],readings:{base:[{id:"E04"}],other:[{id:"E01"}],
      counts:{same:0,different:0,only_base:0,only_other:0,empty:0},
      crosscheck:{status:"compared",counts:{unverified:1},omitted:0,pages:[{
        page_index:0,engines:[["E04"],["E01"]],status:"unverified",base:null,other:null,
        issues:{base:[{kind:"cell_conflict",count:4,atom_id:cell.atom_id}],
          other:[{kind:"grid_mismatch",count:1,atom_id:"other-table"},{kind:"chart_no_text",count:2,atom_id:"other-chart"}]}
      }]}
    }
  }}));
  await page.goto(s.base+"/app/#/jobs/"+job);
  await page.getByRole("tab",{name:"Revisions"}).click();
  const check=page.locator(".ocr-cross");
  await check.locator("summary").click();
  await expect(check).toContainText("Conflicting cell contents · 4 cells");
  await expect(check).toContainText("Grid does not match OCR");
  await expect(check).toContainText("Chart regions found · 2");
  await check.getByRole("button",{name:"Locate first region"}).click();
  await expect(page.locator('polygon[data-evidence="'+cell.atom_id+'"]').first()).toBeVisible();
});

test("batch OCR reopens completed comparisons, filters issues and retries only failed reads",async({page})=>{
  const s=state();
  await login(page,s.keys.operator);
  const batch="batch_"+"9".repeat(32);
  const jobs=["a","b","c"].map(n=>({job_id:"job_"+n,document_id:"doc_"+n,filename:n+".pdf",profile:"cpu",
    rerun_base:{revision:1,status:"succeeded"},result_revision:3,status:"succeeded",
    created_at:new Date().toISOString(),updated_at:new Date().toISOString()}));
  const reads:string[]=[];
  let posts=0;
  page.on("request",req=>{if(req.method()==="POST"&&req.url().includes("/jobs"))posts++});
  await page.route(u=>u.pathname==="/api/v1/jobs"&&u.searchParams.get("batch_id")===batch,
    r=>r.fulfill({json:{jobs,next_cursor:null}}));
  for(const job of jobs){
    await page.route(u=>u.pathname==="/api/v1/documents/"+job.document_id+"/compare",r=>{
      const url=new URL(r.request().url());
      expect(url.searchParams.get("base")).toBe("1");
      expect(url.searchParams.get("other")).toBe("3");
      const id=job.job_id;
      reads.push(id);
      const stale=id==="job_b" && reads.length===2;
      return r.fulfill({json:{document_id:job.document_id,base:{revision:stale?2:1},other:{revision:3},
        readings:{unresolved:id==="job_b"?[{reason:"withheld"}]:[],crosscheck:{
          status:"compared",counts:id==="job_c"?{missing:1}:{same:1},table_issue_pages:id==="job_c"?1:0,
          table_counts:id==="job_c"?{matched:2,changed:1,unverified:3,unpaired:0,context_count:3}:undefined,
          pages:id==="job_a"?[{region_gaps:[{side:"base",atom_id:"a",excerpt:"test"}],number_diffs:[{money:true,symbols:["scale"],base:{stamp_context:true},other:{}}],cny_review:{rows:[{status:"conflict"}]}}]:[]
        }}}});
    });
  }
  await page.goto(s.base+"/app/#/jobs/batch/"+batch);
  const panel=page.locator(".batch-reread");
  await panel.locator("summary").click();
  await panel.getByRole("button",{name:"View existing comparisons · 3"}).click();
  await panel.getByText("Retry unread comparisons only").click();
  await expect(panel.getByText(/Different pages/)).toHaveCount(3);
  expect(reads).toEqual(["job_a","job_b","job_c","job_b"]);
  for(const [name,file] of [["One-sided readings","a"],["Check amounts","a"],["Check numbers","a"],["Check fields","b"],["Check tables","c"],["Incomplete checks","c"]] as const){
    await panel.getByRole("button",{name:name+" · 1"}).click();
    await expect(panel.locator("li")).toHaveCount(1);
    await expect(panel.locator("li")).toContainText(file+".pdf");
    await expect(panel.locator("li a")).toHaveAttribute("href","#/jobs/job_"+file+"/revisions/1");
  }
  await panel.getByRole("button",{name:"All files · 3"}).click();
  await expect(panel.getByText("Matching numbers to verify · 3")).toBeVisible();
  await expect(panel.getByText("Amount conflicts · 1")).toBeVisible();
  await expect(panel.getByText("Numeric symbol changes · 1")).toBeVisible();
  await expect(panel.getByText("Differences with monetary markers · 1")).toBeVisible();
  await panel.getByText("Choose files again").click();
  await expect(panel.locator("input")).toHaveCount(3);
  expect(posts).toBe(0);
});

test("offline OCR demo opens before sign-in and retains both readings on hold", async ({ page }) => {
  await page.goto(state().base + "/app/");
  const opened = page.waitForEvent("popup");
  await page.locator('a[href*="/app/demo/"]').click();
  const demo = await opened;
  await expect(demo.locator("#choices button")).toHaveCount(3);
  await expect(demo.locator("#scan")).toHaveAttribute("href", "inventory.png");
  await demo.locator(".chips button").nth(1).click();
  await expect(demo.locator("#focus")).toHaveAttribute("x", "497");
  await demo.locator("#zoom").click();
  await expect(demo.locator("svg")).toHaveAttribute("viewBox", "397 649 508 262");
  await demo.locator("#choices button").last().click();
  await demo.locator("#lang").click();
  await expect(demo.locator("#progress")).toContainText("1 / 3");
  const download = demo.waitForEvent("download");
  await demo.locator("#save").click();
  const report = JSON.parse(readFileSync(await (await download).path(), "utf8"));
  expect(report.synthetic).toBe(true);
  expect(report.reviews[0]).toMatchObject({status:"held", value:null, readings:["9","g"]});
  expect(report.reviews[1].status).toBe("unseen");
});

test("first pass gaps keep physical page numbers and distinguish failures from empty reads", async ({page})=>{
  const s=state();
  const job=await uploadJob(s.keys.operator,s.files.contract_long,{native_text:"auto"});
  expect(await waitJob(s.keys.operator,job)).toBe("succeeded");
  await login(page,s.keys.operator);
  // Keep the real six-page document and source images. Simulate a mix of provider outcomes.
  await page.route("**/api/v1/jobs/"+job+"/trace",async route=>{
    const response=await route.fetch();
    const trace=await response.json();
    const initial=trace.nodes.find((n:{node_id:string})=>n.node_id==="recognize");
    expect(initial.first_read_pages).toHaveLength(6);
    const rows=initial.first_read_pages;
    Object.assign(rows[0],{dual:true,readings:["E04","E09"]});
    Object.assign(rows[1],{readings:["E04"],failed:["E09"]});
    Object.assign(initial.page_routes.find((r:{page_index:number})=>r.page_index===1),
      {layer:"untrusted",hidden_text:true,strategy:"standard"});
    Object.assign(rows[2],{readings:[],empty:["E04"]});
    Object.assign(rows[3],{readings:[]});
    Object.assign(rows[4],{readings:["E04","E09"]});
    await route.fulfill({response,json:trace});
  });
  await page.goto(s.base+"/app/#/jobs/"+job+"/timeline/recognize/1");
  const panel=page.locator(".first-pages");
  const rows=panel.locator(".first-page");
  await expect(rows).toHaveCount(6);
  await expect(panel).toContainText("Dual OCR 1/6");
  await panel.locator("header button").click();
  await expect(rows).toHaveCount(5);
  await expect(rows.nth(0)).toContainText("Failed · Tesseract");
  await expect(rows.nth(0)).toContainText("Hidden text detected");
  await expect(panel.getByText(/Hidden text detected/)).toHaveCount(1);
  await expect(rows.nth(1)).toContainText("Empty output · PP-OCRv5 Mobile");
  await expect(rows.nth(2)).toContainText("No usable readings recorded");
  await expect(rows.nth(3)).toContainText("Distinct OCR sources unconfirmed");
  await expect(rows.nth(4)).toContainText("Trusted PDF text used without OCR");
  await rows.nth(1).locator("button").click();
  await expect(page.locator(".wb-canvas img")).toHaveAttribute("alt","Page 3");
  await panel.locator("header button").click();
  await expect(rows).toHaveCount(6);
});

test("local OCR model setup downloads a server registration", async ({page}) => {
  await login(page, state().keys.operator);
  await page.locator("nav a", {hasText:"Import"}).click();
  const editor=page.locator(".model-setup");
  await editor.locator(":scope > summary").click();
  await editor.locator("select").selectOption("2");
  const port=editor.locator("input[name=port]");
  await port.fill("8000");
    expect(await port.evaluate(e=>(e as HTMLInputElement).checkValidity())).toBe(false);
  await port.fill("19090");
  const [download]=await Promise.all([page.waitForEvent("download"),editor.getByRole("button").click()]);
  expect(download.suggestedFilename()).toBe("ocr-models.json");
  await expect(editor.getByRole("status")).toContainText("导入OCR模型.command");
  await editor.getByText("Other workspaces and CLI installation").click();
  await expect(editor.locator("code").last()).toContainText("models import");
  expect(JSON.parse(readFileSync(await download.path(),"utf8"))).toEqual({
    models:[{alias:"paddle",preset:"paddle",model:"PaddlePaddle/PaddleOCR-VL",name:"PaddleOCR-VL",version:"1",port:19090}],
  });
});

test("interrupted batch stages missing originals across selections without duplicate uploads",async({page})=>{
  const s=state();
  const open=async()=>{
    await login(page,s.keys.operator);
    await page.locator("nav a",{hasText:"Import"}).click();
  };
  await open();
  const keys:string[]=[];
  await page.route(url=>url.pathname==="/api/v1/jobs",async route=>{
    const req=route.request();
    if(req.method()==="POST"){
      keys.push(req.headers()["idempotency-key"]!);
      if(keys.length===2){
        await route.fulfill({status:503,json:{code:"TEMPORARILY_UNAVAILABLE"}});
        return;
      }
    }
    await route.continue();
  });
  await page.locator("#up-file").setInputFiles([s.files.contract,s.files.invoice,s.files.table]);
  await page.getByRole("combobox",{name:"Extraction template for invoice.pdf"}).selectOption("vat_invoice");
  await page.getByRole("button",{name:"Submit",exact:true}).click();
  const queue=page.getByTestId("upload-queue");
  await expect(queue).toContainText("TEMPORARILY_UNAVAILABLE");
  const saved=()=>page.evaluate(()=>Object.keys(sessionStorage).filter(k=>k.startsWith("ocr.upload.v1:"))
    .map(k=>sessionStorage.getItem(k)));
  const before=await saved();
  const draft=JSON.parse(before[0]!);
  page.on("dialog",dialog=>dialog.accept());
  await open();
  const resume=page.getByTestId("resume-upload");
  await resume.getByRole("button",{name:"Check upload receipts"}).click();
  await expect(resume).toContainText("Files received · 1 · Remaining · 2");
  const choose=page.locator("#resume-files");
  await choose.setInputFiles(s.files.table);
  await expect(resume).toContainText("Matched locally · 1 · Still needed · 1");
  await expect(resume.locator("progress")).toHaveAttribute("value","1");
  await page.locator("nav a",{hasText:"Jobs"}).first().click();
  await page.locator("nav a",{hasText:"Import"}).click();
  await expect(resume.locator(".resume-local")).toContainText("table.pdf");
  await choose.setInputFiles({name:"invoice.pdf",mimeType:"application/pdf",buffer:Buffer.from("%PDF-wrong")});
  await expect(resume.getByRole("alert")).toContainText("did not match");
  await expect(resume.locator(".resume-local")).toContainText("table.pdf");
  await resume.locator(".resume-local button").click();
  await expect(resume).toContainText("Still needed · 2");
  await choose.setInputFiles(s.files.table);
  await expect(resume).toContainText("Still needed · 1");
  expect(await saved()).toEqual(before);
  await choose.setInputFiles(s.files.invoice);
  await expect(queue.getByRole("link",{name:"Open job"})).toHaveCount(1);
  await expect(page.getByRole("combobox",{name:"Extraction template for invoice.pdf"})).toHaveValue("vat_invoice");
  expect(keys).toHaveLength(2);
  await page.getByRole("button",{name:"Submit",exact:true}).click();
  await expect(queue.getByRole("link",{name:"Open job"})).toHaveCount(3);
  expect(keys).toEqual([draft.items[0].key,draft.items[1].key,draft.items[1].key,draft.items[2].key]);
  expect(await saved()).toEqual([]);
});

test("interrupted upload checks receipts and skips a committed file after a lost response",async({page})=>{
  const s=state();
  const open=async()=>{
    await login(page,s.keys.operator);
    await page.locator("nav a",{hasText:"Import"}).click();
  };
  await open();
  const files=[s.files.contract,s.files.invoice];
  await page.locator("#up-file").setInputFiles(files);
  await page.locator("#up-schema").selectOption("purchase_contract");
  await page.getByRole("combobox",{name:"Extraction template for invoice.pdf"}).selectOption("vat_invoice");
  const keys:string[]=[];
  // Let the browser encode the actual multipart file, then drop only the first response.
  await page.evaluate(()=>{
    const original=window.fetch.bind(window);
    let lost=false;
    window.fetch=async(input,options)=>{
      const response=await original(input,options);
      if(!lost&&new URL(response.url).pathname==="/api/v1/jobs"&&options?.method==="POST"&&response.status===202){
        lost=true;
        await response.arrayBuffer();
        return new Response(JSON.stringify({code:"TEMPORARILY_UNAVAILABLE"}),{status:503,headers:{"Content-Type":"application/json"}});
      }
      return response;
    };
  });
  const batches:string[]=[];
  page.on("request",req=>{
    if(req.method()==="POST"&&new URL(req.url()).pathname==="/api/v1/jobs")keys.push(req.headers()["idempotency-key"]!);
  });
  page.on("response",async response=>{
    if(response.request().method()==="POST"&&new URL(response.url()).pathname==="/api/v1/jobs"&&response.ok())
      batches.push((await response.json()).batch_id);
  });
  await page.getByRole("button",{name:"Submit",exact:true}).click();
  const queue=page.getByTestId("upload-queue");
  await expect(queue).toContainText("TEMPORARILY_UNAVAILABLE");
  const stored=()=>page.evaluate(()=>Object.keys(sessionStorage).filter(k=>k.startsWith("ocr.upload.v1:"))
    .map(k=>sessionStorage.getItem(k)));
  const first=await stored();
  expect(first).toHaveLength(1);
  expect(first[0]).not.toContain(".pdf");
  expect(first[0]).not.toContain(s.keys.operator);
  await expect.poll(()=>batches.length).toBe(1);
  const pendingKey=JSON.parse(first[0]!).items[1].key;
  page.on("dialog",dialog=>dialog.accept());
  await open();
  const resume=page.getByTestId("resume-upload");
  await resume.getByRole("button",{name:"Check upload receipts"}).click();
  await expect(resume).toContainText("Files received · 1 · Remaining · 1");
  await expect(resume.locator("li")).toHaveText("contract.pdf");
  const confirmed=await stored();
  expect(JSON.parse(confirmed[0]!).items.map((i:{confirmed:boolean})=>i.confirmed)).toEqual([true,false]);
  expect(confirmed[0]).not.toContain(".pdf");
  await open();
  await page.route(url=>url.pathname==="/api/v1/uploads/receipts",async route=>{
    await route.fulfill({json:{batch_id:batches[0],items:[null,null]}});
  },{times:1});
  await resume.getByRole("button",{name:"Check upload receipts"}).click();
  await expect(resume.getByRole("alert")).toContainText("Could not verify");
  await expect(resume.locator("#resume-files")).toHaveCount(0);
  await resume.getByRole("button",{name:"Check upload receipts"}).click();
  await expect(resume.locator("li")).toHaveText("contract.pdf");
  await page.locator("#resume-files").setInputFiles({name:"invoice.pdf",mimeType:"application/pdf",buffer:Buffer.from("%PDF-different")});
  await expect(resume.getByRole("alert")).toContainText("did not match");
  await page.locator("#resume-files").setInputFiles([...files].reverse());
  await expect(queue.getByRole("link",{name:"Open job"})).toHaveCount(1);
  await expect(page.locator("#up-schema")).toHaveValue("purchase_contract");
  await expect(page.getByRole("combobox",{name:"Extraction template for invoice.pdf"})).toHaveValue("vat_invoice");
  expect(keys).toHaveLength(1);
  await page.getByRole("button",{name:"Submit",exact:true}).click();
  await expect(queue.getByRole("link",{name:"Open job"})).toHaveCount(2);
  expect(keys).toEqual([keys[0],pendingKey]);
  expect(await stored()).toEqual([]);
  await expect.poll(()=>batches.length).toBe(2);
  expect(batches[0]).toMatch(/^batch_/);
  expect(batches[1]).toBe(batches[0]);
  const jobs=await api<{jobs:unknown[]}>(s.keys.operator,"GET","/api/v1/jobs?batch_id="+batches[0]);
  expect(jobs.jobs).toHaveLength(2);
});

test("filename rules preview conflicts and pin a published version without replacing manual choices", async ({page})=>{
  const s=state();
  const custom=await api<{id:string}>(s.keys.admin,"POST","/api/v1/schemas",{
    name:"filename_import", field_names:["shipment_reference"],
  });
  await api(s.keys.admin,"POST",`/api/v1/schemas/${custom.id}/publish`,{allow_breaking:false});
  await login(page,s.keys.operator);
  await page.locator("nav a",{hasText:"Import"}).click();
  const submitted:string[]=[];
  page.on("request",r=>{
    if(r.method()==="POST" && new URL(r.url()).pathname==="/api/v1/jobs") submitted.push(r.url());
  });
  await page.locator("#up-file").setInputFiles([s.files.contract,s.files.invoice]);
  const panel=page.locator(".filename-rules");
  await panel.locator("summary").click();
  const contract=page.getByLabel("Extraction template for contract.pdf");
  const invoice=page.getByLabel("Extraction template for invoice.pdf");
  await panel.getByLabel("Keywords for rule 1").fill("CONTRACT, invoice");
  await panel.getByLabel("Template for rule 1").selectOption("registry:"+custom.id);
  await panel.getByRole("button",{name:"Add rule"}).click();
  await panel.getByLabel("Keywords for rule 2").fill("invoice");
  await panel.getByLabel("Template for rule 2").selectOption("vat_invoice");
  await expect(panel).toContainText("Multiple matches, unchanged");
  await expect(contract).toHaveValue("inherit");
  await panel.getByRole("button",{name:/Apply to 1/}).click();
  await expect(contract).toHaveValue("registry:"+custom.id);
  await expect(invoice).toHaveValue("inherit");
  await invoice.selectOption("vat_invoice");
  await panel.getByRole("button",{name:/Undo 1/}).click();
  await expect(contract).toHaveValue("inherit");
  await expect(invoice).toHaveValue("vat_invoice");
  await panel.getByRole("button",{name:/Apply to 1/}).click();
  expect(submitted).toHaveLength(0);
  await page.getByRole("button",{name:"Submit",exact:true}).click();
  const ids=page.locator(".upload-queue tbody tr code.mono");
  await expect(ids).toHaveCount(2);
  expect(submitted).toHaveLength(2);
  const job=await ids.first().innerText();
  expect(await waitJob(s.keys.operator,job)).toBe("succeeded");
  expect(await waitJob(s.keys.operator,await ids.last().innerText())).toBe("succeeded");
  await page.locator(".upload-queue tbody tr").first().getByRole("link",{name:"Open job"}).click();
  await page.getByRole("tab",{name:"Fields",exact:true}).click();
  await expect(page.getByRole("table",{name:"Fields"})).toContainText("shipment_reference");
});

test("body cues route anonymous PDFs into a published contract and an invoice with clickable evidence",async({page})=>{
  const s=state();
  const custom=await api<{id:string}>(s.keys.admin,"POST","/api/v1/schemas",{
    name:"body_purchase",field_names:["shipment_reference"],
  });
  await api(s.keys.admin,"POST",`/api/v1/schemas/${custom.id}/publish`,{allow_breaking:false});
  await login(page,s.keys.operator);
  await page.locator("nav a",{hasText:"Import"}).click();
  await page.locator("#up-file").setInputFiles([s.files.contract,s.files.invoice].map((f,i)=>({
    name:`scan-${i}.pdf`,mimeType:"application/pdf",buffer:readFileSync(f),
  })));
  await page.locator("#up-schema").selectOption("body");
  const submit=page.getByRole("button",{name:"Submit",exact:true});
  await expect(submit).toBeDisabled();
  const form=page.locator(".body-rules");
  async function rule(i:number,first:string,second:string,target:string){
    const row=form.locator("fieldset").nth(i);
    await row.getByLabel("First cue").fill(first);
    await row.getByLabel("Second cue").fill(second);
    await row.getByLabel("Target template").selectOption(target);
  }
  await rule(0,"采购合同","合同编号","registry:"+custom.id);
  await form.getByRole("button",{name:"Add rule"}).click();
  await rule(1,"发票号码","开票日期","vat_invoice");
  await submit.click();
  const rows=page.locator(".upload-queue tbody tr");
  const ids=rows.locator("code.mono");
  await expect(ids).toHaveCount(2);
  for(const [i,label] of ["body_purchase","vat_invoice"].entries()){
    const job=await ids.nth(i).innerText();
    expect(await waitJob(s.keys.operator,job)).toBe("succeeded");
    const r=await api<{body_route:{label:string;atoms:string[]}}>(s.keys.operator,"GET",`/api/v1/jobs/${job}/result`);
    expect(r.body_route.label).toBe(label);
    expect(r.body_route.atoms).toHaveLength(2);
  }
  await rows.first().getByRole("link",{name:"Open job"}).click();
  await page.getByRole("tab",{name:"Fields",exact:true}).click();
  const panel=page.locator(".template-route");
  await expect(panel).toContainText("body_purchase · v1");
  await panel.getByRole("button",{name:/Second cue.*合同编号/}).click();
  await expect(page.locator("polygon[data-evidence]").first()).toBeVisible();
});

test("amount alerts link to missing total evidence without accepting an empty field", async ({page}) => {
  const s = state();
  const job = await uploadJob(s.keys.operator, s.files.contract, {fields:[
    {name:"total", aliases:["本次核定含税结算总数"], type:"amount", critical:true, required:true},
  ]});
  expect(await waitJob(s.keys.operator,job)).toBe("succeeded");
  await login(page,s.keys.reviewer);
  await page.goto(`${s.base}/app/#/jobs/${job}/amounts`);
  const alerts = page.getByRole("checkbox",{name:"Amount alerts only"});
  await expect(alerts).toBeChecked();
  await page.getByRole("button",{name:/Review missing amount/}).click();
  await expect(alerts).not.toBeChecked();
  await expect(page.getByRole("combobox",{name:"Review by field"})).toHaveValue("total");
  const panel = page.locator(".review-panel");
  await expect(panel.getByRole("button",{name:"Find source lines"})).toBeVisible();
  await expect(panel.getByRole("button",{name:"Accept",exact:true})).toHaveCount(0);
});

test("custom model trial keeps queued files private and recovers a lost acknowledgement",async({page})=>{
  const s=state();
  const id="X_trial_123456789abc";
  await page.route("**/api/v1/engines",async route=>{
    const response=await route.fetch();
    const body=await response.json();
    body.engines.push({id,name:"Demo OCR",kind:"local_http",status:"configured",dispatchable:true,
      enabled_in_profile:true,provider_loaded:true,default:false});
    await route.fulfill({response,json:body});
  });
  await login(page,s.keys.operator);
  await page.locator("nav a",{hasText:"Import"}).click();
  await page.locator("#up-file").setInputFiles(s.files.contract);
  const trial=page.locator(".model-trial");
  await trial.locator("summary").click();
  const expected=(await trial.locator("img").getAttribute("alt"))!.split(" · ");
  const keys:string[]=[];
  const job="job_ocr_sample";
  await page.route(u=>u.pathname==="/api/v1/jobs",async r=>{
    if(r.request().method()!=="POST")return r.continue();
    const bytes=r.request().postDataBuffer()!;
    expect(bytes.includes("ocr-sample-")).toBe(true);
    expect(bytes.includes("contract.pdf")).toBe(false);
    expect(bytes.includes('{"engines":["'+id+'"],"mode":"audit","repair":"off","fields":[]}')).toBe(true);
    keys.push(r.request().headers()["idempotency-key"]!);
    if(keys.length===1)return r.abort();
    return r.fulfill({status:202,json:{job_id:job}});
  });
  await page.route("**/api/v1/jobs/"+job,r=>r.fulfill({json:{job_id:job,status:"succeeded"}}));
  await page.route("**/api/v1/jobs/"+job+"/result",r=>r.fulfill({json:{
    job_id:job,status:"succeeded",partial:false,document:{pages:[{}],candidates:expected.map(text=>({
      engine_id:id,granularity:"line",text,page_index:0,
    }))},
  }}));
  expect(keys).toHaveLength(0);
  await trial.getByRole("button",{name:"Read sample"}).click();
  await trial.getByRole("button",{name:"Resume check"}).click();
  await expect(trial).toContainText("Text matches this sample only");
  await expect(page.locator("#up-engine")).toHaveValue("");
  await trial.getByRole("button",{name:"Use for this batch"}).click();
  await expect(page.locator("#up-engine")).toHaveValue(id);
  await trial.getByRole("button",{name:"New sample and clear comparison"}).click();
  await expect(trial.locator("pre")).toHaveCount(0);
  await expect(page.locator("#up-engine")).toHaveValue(id);
  expect(keys).toHaveLength(2);
  expect(keys[0]).toBeTruthy();
  expect(keys[1]).toBe(keys[0]);
  await expect(page.locator(".upload-queue")).toContainText("contract.pdf");
  await expect(page.locator(".upload-queue code.mono")).toHaveCount(0);
});

test("PDF download flags the affected archive entry and reports searchable text",async({page})=>{
  const s=state();
  await login(page,s.keys.operator);
  await page.locator("nav a",{hasText:"Import"}).click();
  await page.locator("#up-file").setInputFiles([s.files.contract,s.files.invoice]);
  const queue=page.getByTestId("upload-queue");
  await page.getByRole("button",{name:"Submit",exact:true}).click();
  await expect(queue.locator('tbody tr .status[data-value="succeeded"]')).toHaveCount(2,{timeout:90000});
  await queue.getByRole("combobox",{name:"Export format"}).selectOption("searchable_pdf");
  await expect(queue).toContainText("Save TXT or JSON");
  await page.route("**/api/v1/exports/batch",async route=>{
    const response=await route.fetch();
    expect(response.ok()).toBeTruthy();
    await route.fulfill({response,headers:{...response.headers(),"x-omniocr-pdf-gaps":"2"}});
  },{times:1});
  const [zip]=await Promise.all([page.waitForEvent("download"),queue.locator(".batch-export-bar button.primary").click()]);
  expect(await zip.failure()).toBeNull();
  await expect(queue.getByRole("alert")).toContainText("02 · invoice.pdf");
  await queue.getByRole("combobox",{name:"Export format"}).selectOption("json");
  await expect(queue.getByText(/Affected files include/)).toHaveCount(0);
  await queue.getByRole("link",{name:"Open job"}).first().click();
  const controls=page.locator(".export-controls");
  await controls.locator("select").selectOption("searchable_pdf");
  const [pdf]=await Promise.all([page.waitForEvent("download"),controls.locator("button").click()]);
  expect(readFileSync(await pdf.path(),"ascii").startsWith("%PDF")).toBe(true);
  await expect(page.getByText(/Reused [1-9][0-9]* existing text segments/)).toBeVisible();
});

test("model family warning distinguishes aliases from independent OCR",async({page})=>{
  const s=state();
  const job=await uploadJob(s.keys.operator,s.files.contract);
  expect(await waitJob(s.keys.operator,job)).toBe("succeeded");
  const result=await api<{document_id:string;revision:number}>(s.keys.operator,"GET","/api/v1/jobs/"+job+"/result");
  const root="/api/v1/documents/"+result.document_id;
  const base={revision:result.revision},other={revision:result.revision+1};
  const left="X_first_123456789abc",right="X_copy_cba987654321";
  await login(page,s.keys.operator);
  await page.route(u=>u.pathname===root+"/inspect",r=>r.fulfill({json:{revisions:[base,other]}}));
  await page.route(u=>u.pathname===root+"/compare",r=>r.fulfill({json:{
    document_id:result.document_id,base,other,field_changes:[],readings:{base:[{id:left}],other:[{id:right}],
      counts:{same:1,different:0,only_base:0,only_other:0,empty:0},
      field_review:[{base:"amount",other:"amount",status:"engine"}],
      crosscheck:{status:"compared",counts:{same_engine:1},omitted:0,pages:[{
        page_index:0,engines:[[left],[right]],status:"same_engine",source_issue:"shared_family",base:null,other:null
      }]}
    }
  }}));
  await page.goto(s.base+"/app/#/jobs/"+job);
  await page.getByRole("tab",{name:"Revisions"}).click();
  const check=page.locator(".ocr-cross");
  await check.locator("summary").click();
  await expect(check.locator(".banner")).toContainText("Both readings use the same model family");
  await expect(page.locator(".matching-review summary")).toContainText("0/1");
});

test("batch fields show both tax and written warnings for the same amount", async ({page})=>{
  const s=state();
  await login(page,s.keys.operator);
  await page.locator("nav a",{hasText:"Import"}).click();
  await page.locator("#up-file").setInputFiles([s.files.contract,s.files.invoice]);
  await page.locator("#up-schema").selectOption("purchase_contract");
  await page.getByRole("combobox",{name:"Extraction template for invoice.pdf"}).selectOption("vat_invoice");
  await page.getByRole("button",{name:"Submit",exact:true}).click();
  const queue=page.getByTestId("upload-queue");
  await expect(queue.locator('.status[data-value="succeeded"]')).toHaveCount(2,{timeout:90000});
  await page.route(url=>url.searchParams.get("projection")==="preview",async route=>{
    const response=await route.fetch();
    const data=await response.json();
    const amount=data.fields.find((f:{path:string})=>f.path==="amount");
    if(amount) Object.assign(amount,{alerts:["CNY_WORDS_MISMATCH","CNY_TAX_MISMATCH"],alert:"CNY_WORDS_MISMATCH",normalized:null,decision:null,disposition:"needs_review"});
    await route.fulfill({response,json:data});
  });
  const panel=page.locator(".field-preview").filter({visible:true}).first();
  await panel.locator(":scope > button").click();
  const filter=panel.getByRole("checkbox",{name:/Multiple warnings on one field/});
  await filter.check();
  const rows=panel.locator("table.data tbody tr");
  await expect(rows).toHaveCount(1);
  await expect(rows).toContainText("contract.pdf");
  await expect(rows).toContainText("Written and numeric amounts disagree");
  await expect(rows).toContainText("Net plus tax differs");
  await page.getByRole("button",{name:"中文"}).click();
  await expect(rows).toContainText("不含税价与税额之和不等于合同总价");
  await panel.getByRole("checkbox",{name:/同一字段有多项警告/}).uncheck();
  await expect(rows).toHaveCount(2);
});

test("a damaged PDF shows bilingual recovery steps alongside a successful contract", async ({page}) => {
  const s = state();
  await login(page, s.keys.operator);
  await page.locator("nav a", {hasText:"Import"}).click();
  await page.locator("#up-file").setInputFiles(s.files.contract);
  await page.locator("#up-file").setInputFiles({
    name:"damaged.pdf", mimeType:"application/pdf", buffer:Buffer.from("%PDF-1.7\ntruncated")
  });
  await page.getByRole("button", {name:"Submit", exact:true}).click();
  const queue = page.getByTestId("upload-queue");
  const recovery = queue.locator(".batch-recovery");
  await expect(recovery).toContainText("PDF_CORRUPT", {timeout:60000});
  await expect(recovery).toContainText("Export a fresh PDF");
  await expect(queue.locator("tbody tr").filter({hasText:"contract.pdf"}).locator(".status"))
    .toHaveAttribute("data-value","succeeded",{timeout:60000});
  await expect(recovery.getByRole("checkbox")).toHaveCount(1);
  await page.getByRole("button", {name:"中文"}).click();
  await expect(recovery).toContainText("重新导出 PDF");
});

test("MLX presets export valid local IDs and limits for one or all models", async ({page}) => {
  await login(page,state().keys.operator);
  await page.locator("nav a",{hasText:"Import"}).click();
  const editor=page.locator(".model-setup:not(.model-trial)");
  await editor.locator(":scope > summary").click();
  const select=editor.locator("select");
  for(const [choice,count] of [["mlx_glm",1],["mlx_all",3]] as const){
    await select.selectOption(choice,{timeout:3000});
    const port=editor.locator("input[name=port]");
    await expect(port).toHaveValue("19090");
    await port.fill("8000");
    expect(await port.evaluate(e=>(e as HTMLInputElement).checkValidity())).toBe(false);
    await port.fill("19123");
    await expect(editor.locator(".mlx-profile")).toContainText("2048");
    const [download]=await Promise.all([page.waitForEvent("download"),editor.getByRole("button").click()]);
    const data=JSON.parse(readFileSync(await download.path(),"utf8"));
    expect(data.models).toHaveLength(count);
    expect(data.models.map((m:{alias:string})=>m.alias)).toEqual(["mlx_glm","mlx_paddle","mlx_hunyuan"].slice(0,count));
    for(const m of data.models){
      expect(m).toMatchObject({port:19123,max_tokens:2048,timeout_s:120});
      expect(m.version).toMatch(/^v1-[0-9a-f]{12}$/);
    }
  }
  await select.selectOption("0");
  await expect(editor.locator("input[name=model]")).toHaveValue("zai-org/GLM-OCR");
  await expect(editor.locator("input[name=port]")).toHaveValue("");
});
