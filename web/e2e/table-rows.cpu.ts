import {execFileSync} from "node:child_process";
import {expect,test} from "@playwright/test";
import {login,state,uploadJob,waitJob} from "./helpers";
import type {EvidenceReceipt} from "../src/api/types";

test("ADE recovers a failed evidence request and keeps every cell addressable in a shared reading",async({page},info)=>{
  test.skip(!process.env.OMNIOCR_E2E_PPV5,"Local PP-OCRv5 models required");
  const s=state(), key=s.keys.operator, file=info.outputPath("rows.pdf");
  execFileSync("../.venv/bin/python",["-c","import sys; from pathlib import Path; from omniocr.data_factory.invoice import generate_invoice; Path(sys.argv[1]).write_bytes(generate_invoice(711181, rows=15).pdf)",file]);
  const job=await uploadJob(key,file,{
    native_text:"off",engines:["E10","E09"],mode:"audit",languages:"chi_sim+eng",
    dpi:200,repair:"off",schema:{template:"vat_invoice"},
  });
  expect(await waitJob(key,job)).toBe("succeeded");
  await login(page,s.keys.reviewer);
  await page.goto(s.base+"/app/#/jobs/"+job+"/timeline");
  await page.locator(".agent-flow").getByRole("button",{name:"Review OCR conflicts on page 1"}).click();
  const queue=page.locator(".source-queue");
  await queue.locator(".source-groups button").filter({hasText:"2/"}).first().click();
  const load=queue.getByRole("button",{name:"Load evidence"});
  await page.route("**/evidence/query",route=>route.abort("failed"),{times:1});
  await load.click();
  await expect(queue.getByRole("alert").first()).toBeVisible();
  await expect(queue.locator(".hits")).toHaveCount(0);
  const evidence=page.waitForResponse(r=>r.url().endsWith("/evidence/query"));
  await load.click();
  const receipt=await (await evidence).json() as EvidenceReceipt;
  const required=receipt.hits.filter(h=>h.review_required).length;
  const groups=receipt.source_rows!;
  console.log("required",required,"shared",groups?.map(g=>g.members.length));
  expect(groups?.length).toBeGreaterThan(0);
  const list=queue.locator(".hits");
  await expect(list.locator("li:visible")).toHaveCount(required);
  await queue.locator(".row-toggle").click();
  await expect(list.locator(".shared-readings")).toHaveCount(groups.length);
  await expect(list.locator("li:not(.shared-readings):visible,.shared-cells button")).toHaveCount(required);
  const row=list.locator(".shared-readings").first(), cells=row.locator("button");
  await cells.first().click();
  const poly=page.locator("polygon[data-evidence]").first();
  await expect(poly).toBeInViewport();
  const points=await poly.getAttribute("points");
  await cells.nth(1).click();
  await expect(poly).not.toHaveAttribute("points",points!);
  await expect(cells.nth(1)).toHaveAttribute("aria-pressed","true");
  const current=await cells.nth(1).locator("bdi").textContent();
  await page.getByRole("button",{name:"中文"}).click();
  await list.evaluate(el=>el.scrollIntoView({block:"center"}));
  await page.screenshot({path:info.outputPath("rows.png")});
  await queue.locator(".row-toggle").click();
  await expect(list.locator("li:visible")).toHaveCount(required);
  await expect(list.locator("li[data-current=true]")).toContainText(current!);
});
