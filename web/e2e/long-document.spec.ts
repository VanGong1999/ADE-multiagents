import { expect, test } from "@playwright/test";

import { login, state, uploadJob, waitJob } from "./helpers";

const PAGES = 600;
const PNG = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==",
  "base64",
);

test("a 600-page document keeps a constant DOM, loads thumbnails lazily and restores focus", async ({ page }) => {
  const s = state();
  const jobId = await uploadJob(s.keys.operator, s.files.contract);
  expect(await waitJob(s.keys.operator, jobId)).toBe("succeeded");

  // The pipeline result is real; only its page list is widened to 600 pages with distinct renders.
  await page.route(url => url.pathname === `/api/v1/jobs/${jobId}/result`, async (route) => {
    const resp = await route.fetch();
    const body = (await resp.json()) as { document: { pages: Record<string, unknown>[] } };
    const first = body.document.pages[0];
    const extra = Array.from({ length: PAGES - body.document.pages.length }, (_, k) => ({
      ...first,
      page_index: body.document.pages.length + k,
      render_artifact_id: `art_long${String(k).padStart(4, "0")}`,
      atoms: [],
      printed_label: null,
    }));
    body.document.pages = [...body.document.pages, ...extra];
    await route.fulfill({ response: resp, json: body });
  });
  const thumbs: string[] = [];
  await page.route("**/api/v1/artifacts/art_long*", async (route) => {
    thumbs.push(route.request().url());
    await route.fulfill({ status: 200, contentType: "image/png", body: PNG });
  });

  await login(page, s.keys.operator);
  await page.goto(`${s.base}/app/#/jobs/${jobId}`);
  await expect(page.locator('.wb-head .status[data-value="succeeded"]')).toBeVisible({ timeout: 90_000 });
  const list = page.locator("#wb-pages");
  const rows = list.locator("button");
  await expect(rows.first()).toBeVisible();
  const visible = await rows.count();
  expect(visible).toBeLessThan(40);
  await expect(list.locator(".thumb img").first()).toBeVisible();
  expect(thumbs.length).toBeLessThanOrEqual(visible);

  await list.evaluate((el) => {
    el.scrollTop = el.scrollHeight;
  });
  const lastRow = rows.filter({ hasText: `Page ${PAGES}` });
  await expect(lastRow).toBeVisible();
  expect(await rows.count()).toBeLessThan(40);
  await expect.poll(() => list.locator(".thumb img").count()).toBeGreaterThan(5);
  // Only windows the user actually settled on were fetched, never the whole document.
  expect(thumbs.length).toBeLessThan(80);
  expect(new Set(thumbs).size).toBe(thumbs.length);

  await lastRow.click();
  await expect(lastRow).toHaveAttribute("aria-current", "true");
  await expect(page.locator(".canvas-tools").getByText(`Page ${PAGES}`)).toBeVisible();
  expect(await page.evaluate(() => document.activeElement?.closest("#wb-pages") !== null)).toBe(true);

  await page.locator(".canvas-tools").getByRole("button", { name: "Previous", exact: true }).click();
  await expect(rows.filter({ hasText: `Page ${PAGES - 1}` })).toHaveAttribute("aria-current", "true");
});
