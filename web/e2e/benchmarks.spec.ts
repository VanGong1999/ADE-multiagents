import { expect, test } from "@playwright/test";

import { login, state, unnamedControls } from "./helpers";

const cond = (em: number | null, p50: number, truth = 40) => ({
  documents: 4,
  pages: 5,
  fields: { truth_fields: truth, exact_match: em },
  critical_fields: { truth_fields: truth, exact_match: em },
  cer: { micro: 0.1 },
  latency_seconds: { p50, p95: p50 * 2 },
  process: { invocations: 3, critical_auto_accepted_wrong: 0 },
});

const REPORT = {
  generated_at: "2026-12-11T00:00:00+00:00",
  scope: "offline_real",
  dataset: { ref: "smoke@1.0.0#e2e" },
  conditions: {
    slow: {
      ...cond(0.9, 2),
      critical_field_counts_by_split_and_path: {
        test: { "purchase_contract.amount": { correct: 3, strict_match: 1, normalized_only_match: 2, missing: 1 } },
      },
    },
    fast: cond(0.85, 1),
    worse: cond(0.8, 3),
    unlabeled: cond(null, 0.5, 0),
  },
  comparisons: {
    test: {
      "x:field_em": {
        a: "slow",
        b: "fast",
        metric: "field_em",
        absolute_change: -0.05,
        ci95: [-0.1, 0],
        n_clusters: 6,
        status: "no_difference",
      },
    },
  },
  not_run: { judges: "no human calibration labels" },
  run_manifest: {
    command: ["python", "tools/phase5_eval.py", "--seed", "7"],
    git: { commit: "abc1234" },
    seed: 7,
  },
};

test("admin imports a report; readers compare conditions on the Pareto front without accuracy where truth is absent", async ({
  page,
  browser,
}) => {
  const s = state();
  await login(page, s.keys.admin);
  await page.locator("nav a", { hasText: "Benchmarks" }).click();
  await page.locator("#bench-file").setInputFiles({
    name: "eval.json",
    mimeType: "application/json",
    buffer: Buffer.from(JSON.stringify(REPORT)),
  });
  await expect(page.locator("h2#bench-view")).toHaveText("smoke@1.0.0#e2e");
  const diagnostic = page.getByRole("table", { name: "Critical fields on the held-out test set" });
  await expect(diagnostic.locator("tbody tr").first().locator("td, th")).toHaveText([
    "slow", "purchase_contract.amount", "1", "2", "0", "1", "0",
  ]);
  const rows = page.locator("table[aria-label='Conditions'] tbody tr");
  await expect(rows).toHaveCount(4);
  await expect(
    page.locator("svg.bench-plot g[data-pareto='true']"),
  ).toHaveCount(2);
  await expect(rows.filter({ hasText: "unlabeled" })).toContainText(
    "No ground truth: accuracy not reported",
  );
  await expect(
    rows.filter({ hasText: "worse" }).locator("td").last(),
  ).toHaveText("—");
  await expect(
    page.locator("table[aria-label='Paired comparisons'] tbody tr"),
  ).toContainText("[-0.100, 0.000]");
  await expect(page.locator("pre[aria-label='Rerun command']")).toHaveText(
    "python tools/phase5_eval.py --seed 7",
  );
  await expect(page.getByText("no human calibration labels")).toBeVisible();

  await page.locator("#bench-c").selectOption("invocations");
  await expect(
    page.locator("svg.bench-plot g[data-pareto='true']"),
  ).toHaveCount(1);
  await expect(
    page.locator("svg.bench-plot g[data-pareto='true']"),
  ).toHaveAttribute("data-condition", "slow");
  expect(await unnamedControls(page)).toEqual([]);

  const ctx = await browser.newContext();
  const reader = await ctx.newPage();
  await login(reader, s.keys.reviewer);
  await reader.locator("nav a", { hasText: "Benchmarks" }).click();
  await expect(reader.locator("h2#bench-view")).toHaveText("smoke@1.0.0#e2e");
  await expect(reader.locator("#bench-file")).toHaveCount(0);
  await ctx.close();
});

test("batch receipts locate missing fields and preserve their missing evidence after reload", async ({ page }) => {
  await login(page, state().keys.admin);
  await page.locator("nav a", { hasText: "Benchmarks" }).click();
  await page.locator("#bench-file").setInputFiles("../docs/audit/evidence/phase-12/batch-eval.json");
  const heading = page.getByRole("heading", { name: "Batch critical field review" });
  await expect(heading).toBeVisible();
  const id = await page.locator("#bench-pick").inputValue();
  await login(page, state().keys.reviewer);
  await page.locator("nav a", { hasText: "Benchmarks" }).click();
  await page.locator("#bench-pick").selectOption(id);
  const rows = page.getByRole("table", { name: "Batch critical field review" }).locator("tbody tr");
  await expect(rows).toHaveCount(1);
  await expect(rows.first()).toContainText("contract_scan-421002-occlude");
  await expect(rows.first().locator("td")).toContainText(["amount", "Missing", "0 / 0", "—"]);
  await page.getByRole("button", { name: "中文" }).click();
  await page.screenshot({ path: "../docs/audit/evidence/phase-13/web/batch-review-zh.png", fullPage: true });
  await page.getByRole("button", { name: "English" }).click();
  await page.getByLabel("Issues only").uncheck();
  await expect(rows).toHaveCount(24);
  await page.getByLabel("File / template").selectOption("invoice-424003-clean");
  await expect(rows).toHaveCount(3);
  await expect(rows.first()).toContainText("1 / 1");
});

test("batch rerun report displays compared revisions with the remaining OCR omission", async ({ page }) => {
  await login(page, state().keys.admin);
  await page.locator("nav a", { hasText: "Benchmarks" }).click();
  await page.locator("#bench-file").setInputFiles("../docs/audit/evidence/phase-15/batch-rerun.json");
  const rows = page.getByRole("table", { name: "Batch critical field review" }).locator("tbody tr");
  await expect(rows).toHaveCount(1);
  await expect(rows.first()).toContainText("v1 → v2 · Field values match");
  await expect(rows.first()).toContainText("Missing");
});

test("batch OCR review shows visible-reference character errors by page", async ({ page }) => {
  await login(page, state().keys.admin);
  await page.locator("nav a", { hasText: "Benchmarks" }).click();
  await page.getByRole("button", {name: "Import synthetic example"}).click();
  const locations = page.locator(".metric-card").filter({hasText: "Location IoU ≥ 0.5"});
  await expect(locations).toContainText("23 / 23");
  await expect(locations).toContainText("Scorable annotations 23 / 24");
  await expect(page.getByRole("cell", {name: "Occluded label"})).toBeVisible();
  const summary = page.locator("summary").filter({hasText: "OCR character error rate"});
  await expect(summary).toContainText("8.66%");
  await summary.click();
  const table = page.getByRole("table", {name: "OCR character error rate"});
  await expect(table.locator("tbody tr")).toHaveCount(13);
  await page.getByLabel("File / template").selectOption("invoice-424003-clean");
  await expect(table.locator("tbody tr")).toHaveCount(1);
  await expect(table.locator("tbody tr")).toContainText("invoice-424003-clean");
  await page.getByRole("button", {name: "中文"}).click();
  await expect(page.getByText("可评标注 3 / 3")).toBeVisible();
  await page.locator(".batch-diagnostics .toolbar input[type=checkbox]").uncheck();
  await page.screenshot({path: "../docs/audit/evidence/phase-22/web/ocr-review-zh.png", fullPage: true});
});

test("matched batch OCR comparison exposes page regressions and scopes field totals", async ({page})=>{
  await login(page,state().keys.admin);
  await page.locator("nav a", {hasText:"Benchmarks"}).click();
  await page.getByRole("button",{name:"Import comparison pair"}).click();
  const pair=page.getByRole("region",{name:"Matched OCR comparison"});
  await expect(pair).toContainText("8.66% → 5.99%");
  await expect(pair).toContainText("195 → 135");
  const table=pair.getByRole("table");
  await expect(table.locator("tbody tr")).toHaveCount(2);
  await expect(table.locator("tbody tr").first()).toContainText("53 → 22");
  const filter=pair.getByLabel("Filter comparison pages");
  await filter.selectOption("worse");
  await expect(pair).toContainText("No pages match this filter.");
  await filter.selectOption("all");
  await expect(table.locator("tbody tr")).toHaveCount(13);
  await filter.selectOption("changed");
  await page.getByRole("button",{name:"中文"}).click();
  await page.screenshot({path:"../docs/audit/evidence/phase-29/web/compare-zh.png",fullPage:true});
  await page.getByRole("button",{name:"English"}).click();
  await table.getByRole("button",{name:"invoice-424003-clean"}).click();
  await expect(page.getByLabel("File / template")).toHaveValue("invoice-424003-clean");
  await expect(page.locator(".metrics-grid .metric-value").nth(1)).toHaveText("3 / 3");
  await expect(page.locator("summary").filter({hasText:"OCR character error rate"})).toContainText("5.54%");
  const baseline=await pair.locator("select").first().inputValue();
  const current=await page.locator("#bench-pick").inputValue();
  await page.locator("#bench-pick").selectOption(baseline);
  await pair.locator("select").first().selectOption(current);
  await expect(pair).toContainText("5.99% → 8.66%");
  await filter.selectOption("worse");
  await expect(table.locator("tbody tr")).toHaveCount(2);
});

test("contract spacing pair reports transcript changes separately from field scores",async ({page})=>{
  await login(page,state().keys.admin);
  await page.locator("nav a",{hasText:"Benchmarks"}).click();
  await page.getByLabel("Comparison example").selectOption("spacing");
  await page.getByRole("button",{name:"Import comparison pair"}).click();
  const pair=page.getByRole("region",{name:"Matched OCR comparison"});
  await expect(pair).toContainText("160 → 141");
  await expect(pair).toContainText("5.23% → 4.61%");
  await expect(pair.locator("tbody tr")).toHaveCount(11);
  await page.getByRole("button",{name:"中文"}).click();
  await page.screenshot({path:"../docs/audit/evidence/phase-32/web/spacing-zh.png"});
});

test("historical DeepSeek and page evidence comparisons use only aggregate local data",async({page})=>{
  const s=state();
  await login(page,s.keys.admin);
  const egress:string[]=[];
  await page.route("**/*",route=>{
    const url=new URL(route.request().url());
    if(url.protocol.startsWith("http")&&url.origin!==new URL(s.base).origin){
      egress.push(url.origin);
      return route.abort();
    }
    return route.continue();
  });
  await page.locator("nav a",{hasText:"Benchmarks"}).click();
  const block=page.locator(".extraction-study");
  await expect(block).toContainText("deepseek-flash");
  await expect(block).toContainText("18 / 18");
  await expect(block).toContainText("2,965");
  await block.locator("summary").click();
  await expect(block.locator("details tbody tr")).toHaveCount(6);
  await page.getByRole("button",{name:"中文"}).click();
  await block.screenshot({path:"../docs/audit/evidence/phase-41/web/deepseek.png"});
  await block.getByRole("button",{name:"OCR · 多单据 PDF"}).click();
  await expect(block).toContainText("29 / 30");
  await expect(block).toContainText("局部重读建议命中 1 笔，自动放行 0 笔");
  await block.getByRole("combobox").selectOption("purchase_contract");
  await expect(block.locator("tbody tr").last()).toContainText("5 / 6");
  await block.getByRole("combobox").selectOption("purchase_receipt");
  await expect(block.locator("tbody tr").nth(1)).toContainText("12 / 18");
  await expect(block.locator("tbody tr").last()).toContainText("18 / 18");
  await block.getByRole("combobox").selectOption("all");
  await block.screenshot({path:"../docs/audit/evidence/phase-43/web/mixed-dpi.png"});
  const downloaded=page.waitForEvent("download");
  await block.locator("a[download]").click();
  const file=await downloaded;
  const json=JSON.parse(await (await import("node:fs/promises")).readFile(await file.path(),"utf-8"));
  expect(json.modes[1].requests).toBe(3);
  expect(json.amount_review).toEqual({checked:1, proposal_matches:1, automatic_accepts:0});
  expect(json).not.toHaveProperty("approval_usage_after");
  expect(egress).toEqual([]);
});

test("orientation controls keep review proposals separate and match upright pages",async({page})=>{
  await login(page,state().keys.admin);
  await page.locator("nav a",{hasText:"Benchmarks"}).click();
  const study=page.locator(".extraction-study");
  await study.getByRole("button",{name:"Scan orientation"}).click();
  const table=study.getByRole("table",{name:"Scan orientation"});
  await expect(table).toContainText("0 → 21 / 21");
  await expect(table).toContainText("21 → 21 / 21");
  await study.locator("summary").click();
  await expect(study.locator("details tbody tr")).toHaveCount(9);
  await study.getByLabel("Sample group").selectOption("replication");
  await expect(table).toContainText("20 → 20 / 21");
  await expect(table.locator("tbody tr").last().locator("td").last()).toHaveText("1 / 1");
  await study.getByRole("combobox",{name:"Filter by record type"}).selectOption("vat_invoice");
  await expect(table).toContainText("0 → 6 / 6");
  await expect(table).toContainText("5 → 5 / 6");
  await expect(study.locator("details tbody tr")).toHaveCount(3);
  await page.getByRole("button",{name:"中文"}).click();
  await expect(study).toContainText("正向对照");
  await study.getByRole("combobox",{name:"按单据类型查看"}).selectOption("all");
  await study.screenshot({path:"../docs/audit/evidence/phase-46/web/study-zh.png"});
  const downloaded=page.waitForEvent("download");
  await study.locator("a[download]").click();
  const file=await downloaded;
  const json=JSON.parse(await (await import("node:fs/promises")).readFile(await file.path(),"utf-8"));
  expect(json.orientation.replication).toHaveLength(18);
  expect(json.orientation.confirmation).toHaveLength(18);
  expect(JSON.stringify(json.orientation)).not.toMatch(/sha256|seed|97273095/);
});

test("historical model-only results stay distinct from hybrid results",async({page})=>{
  await login(page,state().keys.admin);
  const outbound:string[]=[];
  await page.route("**/*",route=>{
    const url=new URL(route.request().url());
    if(url.protocol.startsWith("http")&&url.origin!==new URL(state().base).origin){
      outbound.push(url.origin);
      return route.abort();
    }
    return route.continue();
  });
  await page.locator("nav a",{hasText:"Benchmarks"}).click();
  const block=page.locator(".extraction-study");
  const selector=block.getByLabel("Historical call batch");
  await expect(block.getByText("DeepSeek only",{exact:true})).toHaveCount(0);
  await selector.selectOption("standalone");
  const model=block.getByRole("row").filter({hasText:"DeepSeek only"}).first();
  for(const value of ["120 / 120","84 / 84","36 / 36","20 / 20","20,987"]) await expect(model).toContainText(value);
  await block.locator("summary").click();
  await expect(block.locator("details tbody tr")).toHaveCount(6);
  await expect(block.locator("details tbody tr").first().locator("td")).toHaveCount(3);
  await page.getByRole("button",{name:"中文"}).click();
  await expect(block).toContainText("仅 DeepSeek");
  await block.screenshot({path:"../docs/audit/evidence/phase-47/web/deepseek-zh.png"});
  await block.getByLabel("选择历史调用批次").selectOption("hybrid");
  await expect(block).not.toContainText("仅 DeepSeek");
  await expect(block).toContainText("18 / 18");
  expect(outbound).toEqual([]);
});

test("paired retry metrics retain failed pages, fields and costs",async({page})=>{
  await login(page,state().keys.admin);
  await page.locator("nav a",{hasText:"Benchmarks"}).click();
  const block=page.locator(".extraction-study");
  await block.getByRole("button",{name:"Retry impact"}).click();
  const cells=block.locator("tbody tr").last().locator("td");
  await expect(cells).toHaveText(["14 / 16","12 / 16","21","193"]);
  await expect(block.locator("tbody tr").first().locator("td")).toHaveText(["10 / 16","8 / 16","16","168"]);
  const group=block.getByLabel("Fault type");
  await group.selectOption({label:"Malformed response"});
  await expect(cells).toHaveText(["1 / 2","0 / 2","2","21"]);
  await group.selectOption({label:"Persistent outage"});
  await expect(cells).toHaveText(["1 / 2","0 / 2","3","26"]);
  await group.selectOption({label:"One local timeout"});
  await expect(cells).toHaveText(["4 / 4","4 / 4","6","52"]);
  await group.selectOption("0");
  await page.getByRole("button",{name:"中文"}).click();
  await expect(block).toContainText("模拟失败");
  await block.screenshot({path:"../docs/audit/evidence/phase-48/web/retry-study-zh.png"});
});

test("paired engine checks keep uploads and reviewer suggestions separate",async({page})=>{
  await login(page,state().keys.admin);
  await page.locator("nav a",{hasText:"Benchmarks"}).click();
  const block=page.locator(".extraction-study");
  await block.getByRole("button",{name:"Engine checks"}).click();
  const rows=block.locator("tbody tr");
  await expect(rows).toHaveCount(4);
  await expect(rows.nth(2).locator("td")).toHaveText(["36 / 36","32 / 36","2 / 36","70 / 108"]);
  await expect(rows.last()).toContainText("108 / 108");
  await block.getByLabel("Print style").selectOption("serif36");
  await expect(rows.last()).toContainText("36 / 36");
  await expect(block).toContainText("6 conflicting amounts");
  await block.getByLabel("Print style").selectOption("all");
  await page.getByRole("button",{name:"中文"}).click();
  await expect(block).toContainText("28 条正确建议");
  await expect(block).toContainText("4 份冲突");
  await block.screenshot({path:"../docs/audit/evidence/phase-49/web/engines-zh.png"});
  const reader=block.locator(".control-reader");
  await reader.locator("summary").click();
  await expect(reader.locator("option")).toHaveCount(36);
  await reader.getByRole("button",{name:"下一张"}).click();
  await expect(reader).toContainText("大小写金额冲突");
  await expect(reader.locator("tbody tr").first().locator("td")).toHaveText(["正确","正确","正确"]);
  await reader.getByRole("button",{name:"原始像素"}).click();
  const photo=reader.locator("img");
  await expect.poll(()=>photo.evaluate(el=>(el as HTMLImageElement).naturalWidth)).toBe(768);
  await reader.getByRole("button",{name:"适应宽度"}).click();
  await block.getByLabel("样张字体").selectOption("sans44");
  await expect(reader.locator("option")).toHaveCount(12);
  await expect.poll(()=>photo.evaluate(el=>(el as HTMLImageElement).naturalWidth)).toBe(1088);
  await reader.getByRole("button",{name:"下一张"}).click();
  await expect(reader).toContainText("大小写金额冲突");
  await photo.evaluate(el=>(el as HTMLImageElement).decode());
  await block.screenshot({path:"../docs/audit/evidence/phase-49/web/controls-zh.png"});
});

test("page language study compares located fields on matched receipt batches",async({page})=>{
  await login(page,state().keys.admin);
  await page.locator("nav a",{hasText:"Benchmarks"}).click();
  const block=page.locator(".extraction-study");
  await block.getByRole("button",{name:"Page language"}).click();
  const rows=block.locator("tbody tr");
  await expect(rows.first().locator("td")).toHaveText(["6 / 12","71 / 82","6 / 10","2 / 2","0","0"]);
  await expect(rows.last().locator("td")).toHaveText(["12 / 12","82 / 82","10 / 10","2 / 2","0","0"]);
  const group=block.getByLabel("Filter by format or language");
  await group.selectOption("jpeg");
  await expect(rows.last().locator("td").nth(1)).toHaveText("26 / 26");
  await expect(rows.last().locator("td").nth(3)).toHaveText("—");
  await block.getByLabel("Receipt batch").selectOption("development");
  await group.selectOption("eng");
  await expect(rows.last().locator("td").nth(1)).toHaveText("41 / 41");
  await group.selectOption("all");
  await block.getByLabel("Receipt batch").selectOption("confirmation");
  await page.getByRole("button",{name:"中文"}).click();
  await expect(block).toContainText("额外读对并定位 11 个字段");
  await block.screenshot({path:"../docs/audit/evidence/phase-50/web/study-zh.png"});
});

test("Deskew controls pair exact fields and abstentions by format",async({page})=>{
  await login(page,state().keys.admin);
  await page.locator("nav a",{hasText:"Benchmarks"}).click();
  const study=page.locator(".extraction-study");
  await study.getByRole("button",{name:"Scan orientation"}).click();
  const panel=study.locator(".skew-study");
  const rows=panel.locator("tbody tr");
  await expect(rows.first()).toContainText("12 → 29 / 30");
  await expect(rows.last()).toContainText("29 → 29 / 30");
  const formats=panel.getByLabel("Filter scan format");
  await formats.selectOption("pdf");
  await expect(rows.first()).toContainText("3 → 10 / 10");
  await formats.selectOption("jpeg");
  await expect(rows.first()).toContainText("4 → 9 / 10");
  await formats.selectOption("all");
  await page.getByRole("button",{name:"中文"}).click();
  await expect(panel).toContainText("小角度纠偏对照");
  await panel.screenshot({path:"../docs/audit/evidence/phase-51/web/study-zh.png"});
});

test("Augment12 compares paired amounts and keeps occlusions out of visible field totals",async({page})=>{
  await login(page,state().keys.admin);
  await page.locator("nav a",{hasText:"Benchmarks"}).click();
  const study=page.locator(".extraction-study");
  await study.getByRole("button",{name:"Image variations"}).click();
  const panel=study.locator(".aug-study");
  const choices=panel.locator(".aug-choices button");
  await expect(choices).toHaveCount(12);
  await expect(panel.locator("[data-variation=motion_blur]")).toHaveAttribute("aria-pressed","true");
  await expect(panel.locator(".aug-summary")).toContainText("6/6 → 0/6");
  for(let i=0;i<12;i++){
    await choices.nth(i).click();
    await expect.poll(()=>panel.locator("img").evaluateAll(imgs=>imgs.filter(img=>(img as HTMLImageElement).naturalWidth>0).length)).toBe(2);
  }
  await panel.locator("[data-variation=occlusion]").click();
  await expect(panel.locator(".aug-summary")).toContainText("3/3");
  await expect(panel.locator("[data-grade=masked]")).toHaveText("Masked · empty");
  await panel.getByRole("combobox",{name:"Choose contract"}).selectOption("570002");
  await expect(panel.locator("img").first()).toHaveAttribute("src",/570002-original/);
  await panel.locator("[data-variation=downsampling]").click();
  await expect(panel.locator("figcaption").last()).toContainText("60 DPI");
  await panel.locator(".toolbar button").click();
  await expect(panel.locator(".aug-crops")).toHaveAttribute("data-pixels","true");
  await panel.locator(".toolbar button").click();
  await panel.locator("[data-variation=motion_blur]").click();
  const pending=page.waitForEvent("download");
  await study.locator("a[download]").click();
  const download=await pending;
  expect(download.suggestedFilename()).toBe("augment12.json");
  const {readFileSync,mkdirSync}=await import("node:fs");
  expect(JSON.parse(readFileSync((await download.path())!,"utf8")).rows).toHaveLength(39);
  await page.getByRole("button",{name:"中文"}).click();
  const dir="../docs/audit/evidence/phase-53/web";
  mkdirSync(dir,{recursive:true});
  await study.screenshot({path:dir+"/motion-zh.png"});
  await panel.locator("[data-variation=stamp]").click();
  await expect(panel.locator("img").last()).toHaveAttribute("src",/stamp/);
  await study.screenshot({path:dir+"/stamp-zh.png"});
});

test("Scan recovery separates new and development controls with before and after totals",async({page})=>{
  await login(page,state().keys.admin);
  await page.locator("nav a",{hasText:"Benchmarks"}).click();
  const study=page.locator(".extraction-study");
  await study.getByRole("button",{name:"Recovery results"}).click();
  const table=study.locator(".scan-study");
  await expect(table.locator("tbody tr")).toHaveCount(5);
  await expect(table.locator(".study-scope")).toContainText("12 → 30 / 30");
  await expect(table.locator("tbody tr").first()).toContainText("0 → 6 / 6");
  await page.getByRole("button",{name:"中文"}).click();
  await study.screenshot({path:"../docs/audit/evidence/phase-54/web/study-zh.png"});
  await table.locator("select").selectOption("development");
  await expect(table.locator("tbody tr")).toHaveCount(13);
  await expect(table.locator(".study-scope")).toContainText("66 → 75 / 75");
  await expect(table.locator("tbody tr",{hasText:"局部遮挡"})).toContainText("3 → 3 / 3");
});

test("Combined scans compare versions, review burden and per-field outcomes",async({page})=>{
  await login(page,state().keys.admin);
  await page.locator("nav a",{hasText:"Benchmarks"}).click();
  const study=page.locator(".extraction-study");
  await study.getByRole("button",{name:"Combined effects"}).click();
  const report=study.locator(".combined-study");
  const group=report.locator("select").first();
  await expect(group).toHaveValue("aligned_holdout");
  await expect(report.locator(".study-scope")).toContainText("v4 → v5");
  await expect(report.locator(".study-scope")).toContainText("0 → 38 / 46");
  await expect(report.locator("tbody tr")).toHaveCount(3);
  await expect(report.locator("tr[data-total=true]")).toContainText("46 → 5");
  await report.locator("select").last().selectOption("amount");
  await expect(report.locator(".study-scope")).toContainText("0 → 8 / 8");
  await report.locator("select").last().selectOption("all");
  await group.selectOption("line_holdout");
  await expect(group).toHaveValue("line_holdout");
  await expect(report.locator(".study-scope")).toContainText("v3 → v4");
  await expect(report.locator(".study-scope")).toContainText("43 → 66 / 68");
  await expect(report.locator(".study-unflagged")).toContainText("Unflagged name errors · 1");
  await expect(report.locator(".word-study")).toContainText("Flagged 1 of 1 errors");
  await expect(report.locator(".word-study")).toContainText("Flagged 2 of 3 errors");
  await expect(report.locator(".study-scope")).toContainText("Correctly empty");
  await report.locator("select").last().selectOption("party_b");
  await expect(report.locator(".study-scope")).toContainText("/ 10");
  await expect(report.locator(".study-unflagged")).toHaveCount(0);
  await report.locator("select").last().selectOption("all");
  await group.selectOption("seal_holdout");
  await expect(report.locator(".study-scope")).toContainText("v2 → v3");
  await expect(report.locator("tbody tr")).toHaveCount(4);
  await expect(report.locator(".study-scope")).toContainText("/ 72");
  await group.selectOption("seal_regression");
  await expect(report.locator(".study-scope")).toContainText("41 → 48 / 48");
  await expect(report.locator(".study-scope")).toContainText("7 gained · 0 lost");
  await report.locator("select").last().selectOption("party_b");
  await expect(report.locator("tr[data-total=true]")).toContainText("→ 8 / 8");
  await report.locator("select").last().selectOption("all");
  await group.selectOption("confirmation");
  await expect(report.locator(".study-scope")).toContainText("15 → 88 / 96");
  await expect(report.locator(".study-scope")).toContainText("38 names flagged, including 2 incorrect readings");
  await expect(report.locator("tbody tr")).toHaveCount(9);
  await report.locator("select").last().selectOption("party_b");
  await expect(report.locator("tr[data-total=true] td[data-error=true]")).toContainText("→ 2");
  await report.locator("select").last().selectOption("all");
  await page.getByRole("button",{name:"中文"}).click();

  await report.locator("select").first().selectOption("development");
  await expect(report.locator(".study-scope")).toContainText("21 → 91 / 96");
  await group.selectOption("line_holdout");
  await group.selectOption("aligned_holdout");
  await study.screenshot({path:"../docs/audit/evidence/phase-61/web/study-zh.png"});
});
