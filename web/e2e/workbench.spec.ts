import { createHash } from "node:crypto";
import { mkdirSync, readFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

import { expect, test, type Page } from "@playwright/test";

import { api, login, state, unnamedControls, uploadJob, waitJob } from "./helpers";

const SHOTS = resolve(dirname(fileURLToPath(import.meta.url)), "..", "..", "docs", "audit", "evidence", "phase-7", "web");

test.describe.configure({ mode: "serial" });

let jobId = "";

async function openWorkbenchWithField(page: Page, id: string, field = "contract_no"): Promise<void> {
  await page.goto(`${state().base}/app/#/jobs/${id}`);
  await expect(page.locator('.wb-head .status[data-value="succeeded"]')).toBeVisible({ timeout: 90_000 });
  const panes = page.locator(".mobile-switch button");
  if (await panes.first().isVisible()) await panes.nth(1).click();
  await page.locator("table[aria-label] button", { hasText: field }).first().click();
  await expect(page.locator(`tr[aria-selected="true"] button`, { hasText: field })).toBeVisible();
}

test("operator uploads, follows progress over SSE and inspects grounded fields", async ({ page }) => {
  const s = state();
  await login(page, s.keys.operator);
  await page.locator("nav a", { hasText: "Import" }).click();
  await page.locator("#up-file").setInputFiles(s.files.contract);
  await page.locator("#up-schema").selectOption("purchase_contract");
  await page.locator("#up-mode").selectOption("balanced");
  await page.getByRole("button", { name: "Submit" }).click();
  const open = page.getByRole("link", { name: "Open job" });
  await expect(open).toBeVisible();
  jobId = (await page.getByTestId("upload-queue").locator("tbody tr code").textContent()) ?? "";
  expect(jobId).toMatch(/^[A-Za-z0-9_-]+$/);
  await open.click();

  // The page opened while the job was queued/running; the stream must carry it to a terminal state.
  await expect(page.locator('.wb-head .status[data-value="succeeded"]')).toBeVisible({ timeout: 90_000 });
  await expect(page.locator(".wb-foot .stage-chip").first()).toBeVisible();

  const fieldButton = page.locator("table[aria-label] button", { hasText: "contract_no" }).first();
  await fieldButton.click();
  const row = page.locator('tr[aria-selected="true"]');
  await expect(row).toContainText("contract_no");
  // Critical fields are never auto-accepted without calibrated evidence.
  await expect(row.locator(".status")).toHaveAttribute("data-value", /needs_review|provisional/);

  const img = page.locator(".wb-canvas img");
  await expect(img).toBeVisible();
  expect(await img.evaluate((el) => (el as HTMLImageElement).naturalWidth)).toBeGreaterThan(0);
  const ev = page.locator("polygon[data-evidence]").first();
  await expect(ev).toHaveCount(1);
  const evBox = await ev.boundingBox();
  const imgBox = await img.boundingBox();
  expect(evBox && imgBox).toBeTruthy();
  if (evBox && imgBox) {
    expect(evBox.x).toBeGreaterThanOrEqual(imgBox.x - 1);
    expect(evBox.y).toBeGreaterThanOrEqual(imgBox.y - 1);
    expect(evBox.x + evBox.width).toBeLessThanOrEqual(imgBox.x + imgBox.width + 1);
  }

  // Rotation keeps the overlay on the image: the evidence box stays inside the rotated page.
  await page.getByRole("button", { name: "Rotate 90°" }).click();
  await expect(page.locator("[data-rotation='90']")).toHaveCount(1);
  const r = await page.locator("[data-rotation='90']").boundingBox();
  const evR = await ev.boundingBox();
  expect(r && evR).toBeTruthy();
  if (r && evR) {
    expect(evR.x).toBeGreaterThanOrEqual(r.x - 1);
    expect(evR.x + evR.width).toBeLessThanOrEqual(r.x + r.width + 1);
    expect(evR.y + evR.height).toBeLessThanOrEqual(r.y + r.height + 1);
  }
  for (let i = 0; i < 3; i++) await page.getByRole("button", { name: "Rotate 90°" }).click();
  await expect(page.locator("[data-rotation='0']")).toHaveCount(1);

  // Source → field: clicking a text box on the page selects the field whose evidence it is.
  await page.locator("table[aria-label] button", { hasText: "amount" }).first().click();
  // Selecting a field scrolls its evidence into the visible part of the canvas.
  await expect(page.locator("polygon[data-evidence]").first()).toBeInViewport();
  const amountBox = await page.locator("polygon[data-evidence]").first().boundingBox();
  expect(amountBox).toBeTruthy();
  // Evidence highlights ignore the pointer, so hit-testing the highlight's centre finds the text box below.
  const lineAtom = await page.evaluate(
    ({ x, y }) => document.elementsFromPoint(x, y).find((el) => el.matches("polygon.line"))?.getAttribute("data-atom") ?? null,
    { x: amountBox ? amountBox.x + amountBox.width / 2 : 0, y: amountBox ? amountBox.y + amountBox.height / 2 : 0 },
  );
  expect(lineAtom).not.toBeNull();
  await page.locator("table[aria-label] button", { hasText: "contract_no" }).first().click();
  await expect(page.locator('tr[aria-selected="true"]')).toContainText("contract_no");
  await page.locator(`polygon.line[data-atom="${lineAtom}"]`).click();
  await expect(page.locator('tr[aria-selected="true"]')).toContainText("amount");

  // Keyboard: J moves to the next field, N jumps to the next one needing attention.
  await page.locator("table[aria-label] button", { hasText: "contract_no" }).first().click();
  await page.locator(".workbench").focus();
  const before = await page.locator('tr[aria-selected="true"]').textContent();
  await page.keyboard.press("j");
  await expect(page.locator('tr[aria-selected="true"]')).not.toHaveText(before ?? "");
  await page.keyboard.press("n");
  await expect(page.locator('tr[aria-selected="true"] .status')).toHaveAttribute(
    "data-value",
    /needs_review|provisional|missing|unreadable|rejected/,
  );

  // Text tab is the accessible list of boxes; JSON and process views load.
  const selectedName = (await page.locator('tr[aria-selected="true"] .field-name .mono').first().textContent()) ?? "";
  await page.getByRole("tab", { name: "Text" }).click();
  await expect(page.locator("ol.lines li").first()).toBeVisible();
  await page.getByRole("tab", { name: "JSON" }).click();
  await expect(page.locator("pre.json")).toContainText(`"name": "${selectedName}"`);
  await expect(page.locator("pre.json")).toContainText('"coordinate_space": "original_render_px"');
  await page.getByRole("tab", { name: "Process" }).click();
  await expect(page.locator(".tabpanel .process-stages summary").first()).toBeVisible();

  // Export the reviewed-or-automatic JSON revision that is on screen.
  await page.getByRole("tab", { name: "Fields" }).click();
  const download = page.waitForEvent("download");
  await page.getByRole("button", { name: "Export JSON" }).click();
  const file = await download;
  expect(file.suggestedFilename()).toMatch(/-r\d+\.json$/);
  await page.getByText(/Exported revision \d+/).click();
  const digest = createHash("sha256").update(readFileSync((await file.path())!)).digest("hex");
  await expect(page.locator(".export-receipt code")).toHaveText(digest);
  await expect(page.locator(".export-receipt strong")).toHaveText(file.suggestedFilename());
  expect(await unnamedControls(page)).toEqual([]);
});

test("reviewer claims, reads evidence and decides; stale ETag shows a conflict", async ({ browser }) => {
  const s = state();
  expect(jobId).not.toBe("");
  const ctxA = await browser.newContext();
  const a = await ctxA.newPage();
  await login(a, s.keys.reviewer);
  await a.locator("nav a", { hasText: "Review" }).click();
  await expect(a.locator("h1")).toHaveText("Review queue");
  const first = a.locator("table[aria-label='Review queue'] tbody tr").filter({ hasText: "contract_no" }).first();
  await expect(first).toBeVisible();
  await first.locator("button").first().click();
  await expect(a.getByRole("button", { name: "Claim" })).toBeVisible();

  // A second tab of the same reviewer still holds the pre-claim ETag.
  const ctxB = await browser.newContext();
  const b = await ctxB.newPage();
  await login(b, s.keys.reviewer);
  await b.locator("nav a", { hasText: "Review" }).click();
  await b.locator("table[aria-label='Review queue'] tbody tr").filter({ hasText: "contract_no" }).first().locator("button").first().click();
  await expect(b.getByRole("button", { name: "Claim" })).toBeVisible();

  await a.getByRole("button", { name: "Claim" }).click();
  await expect(a.getByText("Claimed by me")).toBeVisible();
  await b.getByRole("button", { name: "Claim" }).click();
  await expect(b.getByRole("alert")).toContainText("Someone else updated this item");

  // Deciding needs evidence first; the receipt is bound to the claimed version.
  await expect(a.getByRole("button", { name: "Accept" })).toBeDisabled();
  await a.getByRole("button", { name: "Load evidence" }).click();
  await expect(a.locator("ul.hits li").first()).toBeVisible();
  await expect(a.getByRole("img", { name: "Original review evidence" })).toBeVisible();
  const showPage = a.getByRole("button", { name: "Show full page" });
  if (await showPage.count()) {
    await showPage.click();
    await a.getByRole("button", { name: "Show evidence region" }).click();
  }
  await a.getByRole("button", { name: "中文" }).click();
  await expect(a.getByRole("img", { name: "审核证据原图" })).toBeVisible();
  await a.locator(".review-source").scrollIntoViewIfNeeded();
  const screenshots = resolve(SHOTS, "../../phase-9/web");
  mkdirSync(screenshots, { recursive: true });
  await a.screenshot({ path: join(screenshots, "review-source-zh.png") });
  await a.getByRole("button", { name: "English" }).click();
  await a.getByRole("button", { name: "Accept" }).click();
  await expect(a.getByText("Decision recorded")).toBeVisible();
  await expect(a.getByRole("table", {name:"Decision history"}).getByRole("cell", {name:"Accept",exact:true})).toBeVisible();
  await a.locator("#rv-status").selectOption("");
  await expect(a.locator("table[aria-label='Review queue'] .status").filter({ hasText: /Resolved|second review/i }).first()).toBeVisible();
  await ctxA.close();
  await ctxB.close();
});

test("viewer sees no write actions and a revoked key ends the session", async ({ page }) => {
  const s = state();
  await login(page, s.keys.viewer);
  await expect(page.locator("nav a", { hasText: "Import" })).toHaveCount(0);
  // Viewers may read the queue (reviews:read) but never claim or decide (reviews:write).
  await page.locator("nav a", { hasText: "Review" }).click();
  await page.locator("#rv-status").selectOption("");
  await page.locator("table[aria-label='Review queue'] tbody tr").first().locator("button").first().click();
  await expect(page.locator("section.review-panel")).toBeVisible();
  await expect(page.getByRole("button", { name: "Claim" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Accept" })).toHaveCount(0);
  await page.locator("nav a", { hasText: "Jobs" }).click();
  await expect(page.locator("table[aria-label='Job center'] tbody tr").first()).toBeVisible();
  await expect(page.getByRole("button", { name: "Cancel" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Rerun" })).toHaveCount(0);

  const me = await api<{ principal_id: string; workspace_id: string }>(s.keys.viewer, "GET", "/api/v1/me");
  const keys = await api<{ keys: { id: string; principal_id: string; revoked_at: string | null }[] }>(
    s.keys.admin,
    "GET",
    `/api/v1/workspaces/${me.workspace_id}/keys`,
  );
  const mine = keys.keys.find((k) => k.principal_id === me.principal_id && !k.revoked_at);
  expect(mine).toBeTruthy();
  await api(s.keys.admin, "DELETE", `/api/v1/workspaces/${me.workspace_id}/keys/${mine?.id ?? ""}`);
  await page.getByRole("button", { name: "Refresh jobs" }).first().click();
  await expect(page.locator("#api-key")).toBeVisible();
  await expect(page.getByText("Your session ended")).toBeVisible();
  expect(await page.evaluate(() => [localStorage.length, document.cookie])).toEqual([0, ""]);
});

test("schema studio and relation graph are reachable from the workbench", async ({ page }) => {
  const s = state();
  await login(page, s.keys.operator);
  await page.locator("nav a", { hasText: "Schemas" }).click();
  await page.locator("#sc-name").fill("e2e_contract");
  await page.locator("#sc-tpl").selectOption("purchase_contract");
  await page.getByRole("button", { name: "New draft from template" }).click();
  await expect(page.locator("#sc-doc")).toHaveValue(/contract_no/);
  await page.getByRole("button", { name: "Validate" }).click();
  await expect(page.getByText(/Valid, digest/)).toBeVisible();
  await page.getByRole("button", { name: "Save draft" }).click();
  await expect(page.getByText("Saved")).toBeVisible();

  const job = await api<{ document_id: string }>(s.keys.operator, "GET", `/api/v1/jobs/${jobId}`);
  await page.goto(`${s.base}/app/#/jobs/${jobId}`);
  await page.getByRole("link", { name: "Relations" }).click();
  await expect(page.locator("h1")).toContainText(job.document_id);
  await expect(page.getByText(/Nodes \d+ · Edges \d+/)).toBeVisible();
});

test("bilingual screenshots at the four reference viewports without horizontal overflow", async ({ browser }) => {
  const s = state();
  mkdirSync(SHOTS, { recursive: true });
  const long = await (async () => {
    const form = new FormData();
    const pdf = await import("node:fs").then((fs) => fs.readFileSync(s.files.contract_long));
    form.set("file", new Blob([pdf], { type: "application/pdf" }), "contract_long.pdf");
    form.set("options", JSON.stringify({ schema: { template: "purchase_contract" } }));
    const r = await fetch(`${s.base}/api/v1/jobs`, {
      method: "POST",
      headers: { Authorization: `Bearer ${s.keys.operator}`, "Idempotency-Key": "e2e-long" },
      body: form,
    });
    expect(r.status).toBe(202);
    return ((await r.json()) as { job_id: string }).job_id;
  })();
  expect(await waitJob(s.keys.operator, long)).toBe("succeeded");

  const sizes: [number, number][] = [
    [1440, 900],
    [1280, 800],
    [1024, 768],
    [390, 844],
  ];
  for (const locale of ["zh-CN", "en-US"]) {
    for (const [w, h] of sizes) {
      const ctx = await browser.newContext({ locale, viewport: { width: w, height: h }, timezoneId: "UTC" });
      const page = await ctx.newPage();
      await login(page, s.keys.operator);
      await openWorkbenchWithField(page, long);
      if (w < 760) {
        await expect(page.locator(".wb-canvas")).toBeHidden();
        await page.screenshot({ path: join(SHOTS, `workbench-${locale}-${w}x${h}-fields.png`) });
        await page.locator(".mobile-switch button").first().click();
        await expect(page.locator(".wb-canvas")).toBeVisible();
        await expect(page.locator("polygon[data-evidence]").first()).toBeInViewport();
      }
      if (w <= 1100) {
        // Narrow layouts hide the page rail behind a toggle; it must still reach every page.
        await page.locator(".pages-toggle").click();
        await page.locator("#wb-pages button").nth(1).click();
        await expect(page.locator("#wb-pages")).toBeHidden();
        await expect(page.locator(".canvas-tools .meta").last()).toHaveText(locale === "zh-CN" ? "第 2 页" : "Page 2");
        await page.locator(".pages-toggle").click();
        await page.locator("#wb-pages button").first().click();
      }
      await page.waitForTimeout(200);
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
      expect(overflow, `${locale} ${w}x${h}`).toBeLessThanOrEqual(0);
      expect(await page.evaluate(() => document.documentElement.lang)).toBe(locale === "zh-CN" ? "zh-CN" : "en");
      await page.screenshot({ path: join(SHOTS, `workbench-${locale}-${w}x${h}.png`) });
      await ctx.close();
    }
  }
});

test("expert details, table grid states and revision comparison", async ({ page }) => {
  const s = state();
  expect(jobId).not.toBe("");
  await login(page, s.keys.operator);

  // Expert view: calibration is shown as a number or explicitly as not calibrated, never as a bare confidence.
  await openWorkbenchWithField(page, jobId);
  await expect(page.getByTestId("page-progress")).toHaveText("Pages 2/2 done");
  await expect(page.getByTestId("unresolved")).toHaveText(/Unresolved critical fields: [1-9]\d*/);
  await page.locator("details.expert summary").click();
  const pc = page.locator("details.expert dt", { hasText: "Calibrated probability" }).locator("xpath=following-sibling::dd[1]");
  await expect(pc).toHaveText(/^(Not calibrated|0(\.\d+)?|1)$/);
  await expect(page.locator("details.expert dt", { hasText: "Engine sources" })).toBeVisible();

  // Revision comparison: a narrower reparse removes fields, and both values are shown side by side.
  const job = await api<{ document_id: string }>(s.keys.operator, "GET", `/api/v1/jobs/${jobId}`);
  const re = await api<{ job_id: string }>(s.keys.operator, "POST", `/api/v1/documents/${job.document_id}/parse`, {
    options: { fields: [{ name: "contract_no", aliases: ["合同编号"], type: "identifier", critical: true }] },
  });
  expect(await waitJob(s.keys.operator, re.job_id)).toBe("succeeded");
  await page.getByRole("tab", { name: "Revisions" }).click();
  const changes = page.locator("table[aria-label='Revisions'] tbody tr");
  await expect(changes.first()).toBeVisible();
  const removed = page.locator("table[aria-label='Revisions'] tr[data-change='removed']");
  expect(await removed.count()).toBeGreaterThan(0);
  await expect(page.locator("table[aria-label='Revisions'] tr", { hasText: /^contract_no/ })).toHaveCount(0);
  await expect(removed.first().locator("td").nth(3)).toHaveText("Not in this revision");
  await expect(removed.first().locator("td").nth(2)).not.toHaveText("Not in this revision");

  // Ruled table: text, verified-blank cells are distinguished, and a cell selects its box on the page.
  const tableJob = await uploadJob(s.keys.operator, s.files.table);
  expect(await waitJob(s.keys.operator, tableJob)).toBe("succeeded");
  await page.goto(`${s.base}/app/#/jobs/${tableJob}`);
  await expect(page.locator('.wb-head .status[data-value="succeeded"]')).toBeVisible({ timeout: 90_000 });
  await page.getByRole("tab", { name: "Tables" }).click();
  const grid = page.locator("table.grid");
  await expect(grid).toHaveCount(1);
  await expect(grid.locator("td")).toHaveCount(12);
  await expect(grid.locator('td[data-content="text"]')).toHaveCount(11);
  await expect(grid.locator('td[data-content="empty"]')).toHaveText("Blank");
  const cell = grid.locator('td[data-content="text"] button').first();
  await expect(cell).toContainText("Item");
  await cell.click();
  await expect(cell).toHaveAttribute("aria-pressed", "true");
  await expect(page.locator("polygon[data-evidence]")).toHaveCount(1);
  await page.getByRole("tab", { name: "Parsed page" }).click();
  const representation = page.getByRole("combobox", { name: "Table representation" });
  await representation.selectOption("html");
  await page.locator(".parsed-page summary", { hasText: "HTML" }).first().click();
  await expect(page.locator(".parsed-page details[open] pre").first()).toContainText("<table>");
  await representation.selectOption("json");
  await page.locator(".parsed-page summary", { hasText: "JSON" }).first().click();
  await expect(page.locator(".parsed-page details[open] pre").first()).toContainText('"row_span"');
  await page.getByRole("button", { name: "中文" }).click();
  const screenshots = resolve(SHOTS, "../../phase-10/web");
  mkdirSync(screenshots, { recursive: true });
  await page.screenshot({ path: join(screenshots, "table-source-zh.png") });
  expect(await unnamedControls(page)).toEqual([]);
});

test("invoice reviewer follows a mismatched total to the source tax field", async ({ page }) => {
  const s = state();
  const id = await uploadJob(s.keys.operator, s.files.invoice, { schema: { template: "vat_invoice" } });
  expect(await waitJob(s.keys.operator, id)).toBe("succeeded");
  await login(page, s.keys.reviewer);
  await openWorkbenchWithField(page, id, "total");
  const detail = page.locator(".detail");
  await expect(detail).toContainText("The printed amount differs from the calculated total");
  await expect(detail).toContainText("Calculated at extraction");
  await detail.getByText("Calculated at extraction").scrollIntoViewIfNeeded();
  const screenshots = resolve(SHOTS, "../../phase-8/web");
  mkdirSync(screenshots, { recursive: true });
  await page.screenshot({ path: join(screenshots, "invoice-calculation.png") });
  await page.getByRole("button", { name: "中文" }).click();
  await expect(detail).toContainText("提取时的计算值");
  await page.screenshot({ path: join(screenshots, "invoice-calculation-zh.png") });
  await detail.getByRole("button", { name: "合计税额" }).click();
  await expect(page.locator('tr[aria-selected="true"]')).toContainText("tax_amount");
  await expect(page.locator("polygon[data-evidence]").first()).toBeVisible();
});

test("two reviewers correct a total and the workbench preserves the originally read amount", async ({ browser }) => {
  const s = state();
  const id = await uploadJob(s.keys.operator, s.files.invoice, { schema: { template: "vat_invoice" } });
  expect(await waitJob(s.keys.operator, id)).toBe("succeeded");
  const original = await api<{ fields: { name: string; raw: string }[] }>(s.keys.operator, "GET", `/api/v1/jobs/${id}/result`);
  const raw = original.fields.find(f => f.name === "total")!.raw;
  for (const key of [s.keys.reviewer, s.keys.admin]) {
    const context = await browser.newContext();
    try {
      const page = await context.newPage();
      await login(page, key);
      await openWorkbenchWithField(page, id, "total");
      await page.getByRole("tab", { name: "Review items" }).click();
      await page.getByRole("button", { name: "total", exact: true }).click();
      const panel = page.locator(".review-panel");
      await expect(panel).toContainText(raw);
      await panel.getByRole("button", { name: "Load evidence" }).click();
      if (key === s.keys.admin) {
        await expect(panel.getByRole("heading", { name: "First reviewer’s proposal" })).toBeVisible();
        await panel.getByRole("button", { name: "Use proposed value" }).click();
        await expect(panel.getByLabel("Corrected value")).toHaveValue("987.65");
      } else {
        await panel.getByLabel("Corrected value").fill("987.65");
      }
      await panel.getByRole("button", { name: "Correct", exact: true }).click();
      await expect(panel.getByRole("status").filter({ hasText: "Decision recorded" })).toBeVisible();
      await page.getByRole("tab", { name: "Fields", exact: true }).click();
      await page.locator(".field-name").filter({ hasText: "total" }).first().click();
      const detail = page.locator(".detail");
      await expect(detail).toContainText(raw);
      if (key === s.keys.admin) {
        await expect(detail).toContainText("987.65");
        await expect(detail).toContainText("The manual correction has no unique source citation");
        await expect(detail).toContainText("Manually corrected");
      } else {
        await expect(detail).not.toContainText("987.65");
      }
    } finally {
      await context.close();
    }
  }
});

test("page coverage opens the omitted OCR region on its original page", async ({ page }) => {
  const s = state();
  const id = await uploadJob(s.keys.operator, s.files.contract_gap, { repair: "off", native_text: "off" });
  expect(await waitJob(s.keys.operator, id)).toBe("succeeded");
  const result = await api<{
    verification: { coverage: Record<string, { status: string; gap_regions: [number, number, number, number][] }> };
  }>(s.keys.operator, "GET", `/api/v1/jobs/${id}/result`);
  const coverage = result.verification.coverage["1"];
  if (!coverage?.gap_regions[0]) throw new Error("missing expected second-page gap");
  expect(coverage.status).toBe("gaps");
  expect(coverage.gap_regions.length).toBeGreaterThan(0);

  await login(page, s.keys.operator);
  await page.goto(`${s.base}/app/#/jobs/${id}`);
  await page.getByRole("tab", { name: "Process" }).click();
  const outcome = page.getByRole("region", { name: "Page recognition results" });
  await expect(outcome.locator("li")).toHaveCount(2);
  await outcome.getByRole("button", { name: "View page 2 source" }).click();
  await expect(page.locator(".wb-canvas img")).toHaveAttribute("alt", "Page 2");
  const gaps = page.locator(".wb-canvas rect.coverage-gap");
  await expect(gaps).toHaveCount(coverage.gap_regions.length);
  const [left, top, right, bottom] = coverage.gap_regions[0];
  for (const [attr, value] of Object.entries({ x: left, y: top, width: right - left, height: bottom - top })) {
    await expect(gaps.first()).toHaveAttribute(attr, String(value));
  }
  await page.getByRole("checkbox", { name: /Coverage gaps/ }).uncheck();
  await expect(gaps).toHaveCount(0);
  await page.getByRole("checkbox", { name: /Coverage gaps/ }).check();
  await page.getByRole("button", { name: "中文" }).click();
  const shot = resolve(SHOTS, "../../phase-14/web/page-coverage-zh.png");
  await page.screenshot({ path: shot });
});

test("repair stage shows actual attempts and locates the reread crop", async ({ page }) => {
  const s = state();
  const job = await uploadJob(s.keys.operator, s.files.contract_gap, { mode: "accurate", native_text: "off" });
  expect(await waitJob(s.keys.operator, job)).toBe("succeeded");
  const detail = await api<{ machine: { diagnoses: {region: [number, number, number, number] | null; diagnosis_id:string}[]; attempts: { diagnosis_id:string; roi: [number, number, number, number] | null }[] } }>(
    s.keys.operator, "GET", `/api/v1/jobs/${job}/repairs?detail=summary&attempt=1`,
  );
  const match = detail.machine.attempts.find(a => a.roi);
  const roi = match?.roi;
  const target = detail.machine.diagnoses.find(d => d.diagnosis_id === match?.diagnosis_id)?.region;
  if (!roi) throw new Error("fixture did not exercise a local OCR reread");
  await login(page, s.keys.operator);
  await page.goto(`${s.base}/app/#/jobs/${job}`);
  await page.getByRole("tab", { name: "Process" }).click();
  await page.locator('details[data-node="repair"] > summary').click();
  const history = page.getByRole("region", { name: "Local reread history" });
  await page.getByRole("button",{name:"Verify run evidence"}).click();
  const verified=page.locator(".trace-raster");
  await expect(verified).toContainText(/Verified [1-9][0-9]* OCR image inputs/);
  await expect(verified).toHaveAttribute("data-error","false");
  await expect(history).toContainText("Missing text region");
  const raster=history.locator(".roi-receipt").first();
  await expect(raster).toContainText("Response recorded");
  await expect(raster).toContainText(`${roi[2]-roi[0]} × ${roi[3]-roi[1]} px`);
  await expect(history).toContainText("FIXTURE");
  const receipt = history.locator("details").filter({ has: page.locator("summary", { hasText: "Call receipt" }) }).first();
  await receipt.locator("summary").click();
  await expect(receipt).toContainText("Page calls remaining");
  await expect(receipt.locator("dd.mono")).toHaveText(/^[0-9a-f]{64}$/);
  await receipt.locator("summary").click();
  await history.getByRole("button", { name: "Show reread area" }).first().click();
  if (!target) throw new Error("no repair target");
  const inner = page.locator(".wb-canvas rect.repair-target");
  await expect(inner).toHaveAttribute("x", String(target[0]));
  await expect(inner).toHaveAttribute("height", String(target[3]-target[1]));
  const rect = page.locator(".wb-canvas rect.repair-region");
  await expect(rect).toHaveAttribute("x", String(roi[0]));
  await expect(rect).toHaveAttribute("width", String(roi[2] - roi[0]));
  await expect(page.locator(".wb-canvas img")).toHaveAttribute("alt", "Page 2");
  await page.getByRole("button", { name: "中文" }).click();
  const localized=page.locator(".repair-history .roi-receipt").first();
  await expect(localized).toContainText("已记录响应");
  await localized.evaluate(el=>el.scrollIntoView({block:"center"}));
  await page.screenshot({ path: resolve(SHOTS, "../../phase-60/web/repair-history-zh.png") });
});
