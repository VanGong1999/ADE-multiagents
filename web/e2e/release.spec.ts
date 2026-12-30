import { mkdirSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

import { api, login, state, uploadJob, waitJob } from "./helpers";

const OUT = resolve(dirname(fileURLToPath(import.meta.url)), "..", "..", "docs", "audit", "evidence", "phase-7", "web");
const WCAG = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];
const SELECT_P95_MS = 250;
const FIRST_INTERACTION_MS = 2500;

test.describe.configure({ mode: "serial" });

let jobId = "";
let documentId = "";

function pct(xs: number[], p: number): number {
  const s = [...xs].sort((a, b) => a - b);
  return s[Math.min(s.length - 1, Math.max(0, Math.ceil((p / 100) * s.length) - 1))] ?? Number.NaN;
}

async function settled(page: Page): Promise<void> {
  await expect(page.locator("main h1, .wb-head").first()).toBeVisible();
  await page.waitForLoadState("networkidle");
}

test.beforeAll(async () => {
  const s = state();
  jobId = await uploadJob(s.keys.admin, s.files.contract, { schema: { template: "purchase_contract" } });
  expect(await waitJob(s.keys.admin, jobId)).toBe("succeeded");
  documentId = (await api<{ document_id: string }>(s.keys.admin, "GET", `/api/v1/jobs/${jobId}`)).document_id;
  mkdirSync(OUT, { recursive: true });
});

test("automated WCAG 2.2 AA scan of every page in both languages", async ({ browser }) => {
  const s = state();
  const pages: [string, string][] = [
    ["overview", "#/overview"],
    ["upload", "#/upload"],
    ["jobs", "#/jobs"],
    ["workbench", `#/jobs/${jobId}`],
    ["reviews", "#/reviews"],
    ["schemas", "#/schemas"],
    ["graph", `#/graph/${documentId}`],
    ["benchmarks", "#/benchmarks"],
    ["admin", "#/admin"],
  ];
  const report: {
    locale: string;
    page: string;
    violations: { id: string; impact: string | null; targets: string[] }[];
  }[] = [];
  for (const locale of ["zh-CN", "en-US"]) {
    const ctx = await browser.newContext({ locale, timezoneId: "UTC", viewport: { width: 1440, height: 900 } });
    const page = await ctx.newPage();
    await login(page, s.keys.admin);
    for (const [name, hash] of pages) {
      await page.goto(`${s.base}/app/${hash}`);
      await settled(page);
      const r = await new AxeBuilder({ page }).withTags(WCAG).analyze();
      report.push({
        locale,
        page: name,
        violations: r.violations.map((v) => ({
          id: v.id,
          impact: v.impact ?? null,
          targets: v.nodes.map((x) => x.target.join(" ")),
        })),
      });
    }
    await ctx.close();
  }
  writeFileSync(join(OUT, "a11y.json"), JSON.stringify({ tags: WCAG, engine: "axe-core", report }, null, 2) + "\n");
  expect(report.filter((x) => x.violations.length > 0)).toEqual([]);
});

test("keyboard alone selects a field and reveals its source box", async ({ page }) => {
  const s = state();
  await login(page, s.keys.admin);
  await page.goto(`${s.base}/app/#/jobs/${jobId}`);
  await expect(page.locator('.wb-head .status[data-value="succeeded"]')).toBeVisible({ timeout: 90_000 });
  const target = page.locator("table[aria-label] button", { hasText: "contract_no" }).first();
  let reached = false;
  for (let i = 0; i < 80 && !reached; i++) {
    await page.keyboard.press("Tab");
    reached = await target.evaluate((el) => el === document.activeElement);
  }
  expect(reached, "contract_no reachable by Tab").toBe(true);
  await page.keyboard.press("Enter");
  await expect(page.locator('tr[aria-selected="true"] button', { hasText: "contract_no" })).toBeVisible();
  await expect(page.locator("polygon[data-evidence]").first()).toBeVisible();
});

test("measured first interaction and warm field-to-highlight latency", async ({ browser }) => {
  const s = state();
  const ctx = await browser.newContext({ locale: "en-US", timezoneId: "UTC", viewport: { width: 1440, height: 900 } });
  const page = await ctx.newPage();

  // The key lives only in tab memory, so a reload lands on sign-in: measure that load, then in-app opening.
  const signIn: number[] = [];
  for (let i = 0; i < 5; i++) {
    await page.goto("about:blank");
    const t0 = Date.now();
    await page.goto(`${s.base}/app/`);
    await expect(page.locator("#api-key")).toBeEditable();
    signIn.push(Date.now() - t0);
  }
  await login(page, s.keys.admin);
  const first: number[] = [];
  for (let i = 0; i < 5; i++) {
    await page.evaluate(() => (window.location.hash = "#/jobs"));
    await expect(page.locator("main h1")).toBeVisible();
    const t0 = Date.now();
    await page.evaluate((id) => (window.location.hash = `#/jobs/${id}`), jobId);
    await expect(page.locator(".workbench table[aria-label] tbody button").first()).toBeEnabled();
    first.push(Date.now() - t0);
  }

  const fields = page.locator(".workbench table[aria-label] tbody button");
  const n = await fields.count();
  expect(n).toBeGreaterThan(1);
  const select: number[] = [];
  for (let i = 0; i < 40; i++) {
    const b = fields.nth(i % n);
    const ms = await b.evaluate(
      (el) =>
        new Promise<number>((done) => {
          const t0 = performance.now();
          (el as HTMLElement).click();
          const tick = () => {
            const row = el.closest("tr");
            if (row?.getAttribute("aria-selected") === "true") {
              requestAnimationFrame(() => done(performance.now() - t0));
            } else requestAnimationFrame(tick);
          };
          requestAnimationFrame(tick);
        }),
    );
    select.push(ms);
  }
  const nav = await page.evaluate(() => {
    const e = performance.getEntriesByType("navigation")[0] as PerformanceNavigationTiming | undefined;
    const fcp = performance.getEntriesByName("first-contentful-paint")[0];
    return {
      dom_content_loaded_ms: e ? Math.round(e.domContentLoadedEventEnd) : null,
      load_ms: e ? Math.round(e.loadEventEnd) : null,
      first_contentful_paint_ms: fcp ? Math.round(fcp.startTime) : null,
      transfer_bytes: e ? e.transferSize : null,
    };
  });
  const result = {
    conditions: {
      browser: `chromium ${browser.version()}`,
      viewport: "1440x900",
      server: "loopback, tools/web_e2e_server.py, mock engine",
      cache: "warm HTTP cache after the first sign-in load; selection warm",
      excludes: "upload and OCR time (job already succeeded)",
    },
    sign_in_ready_ms: { runs: signIn, p50: pct(signIn, 50), max: Math.max(...signIn), target: FIRST_INTERACTION_MS },
    workbench_first_interaction_ms: {
      runs: first,
      p50: pct(first, 50),
      max: Math.max(...first),
      target: FIRST_INTERACTION_MS,
    },
    select_to_highlight_ms: {
      runs: select.length,
      p50: Math.round(pct(select, 50) * 10) / 10,
      p95: Math.round(pct(select, 95) * 10) / 10,
      target_p95: SELECT_P95_MS,
    },
    navigation: nav,
  };
  writeFileSync(join(OUT, "perf.json"), JSON.stringify(result, null, 2) + "\n");
  await ctx.close();
  expect(Math.max(...signIn)).toBeLessThanOrEqual(FIRST_INTERACTION_MS);
  expect(Math.max(...first)).toBeLessThanOrEqual(FIRST_INTERACTION_MS);
  expect(pct(select, 95)).toBeLessThanOrEqual(SELECT_P95_MS);
});
