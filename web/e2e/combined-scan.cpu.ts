import {execFile} from "node:child_process";
import {promisify} from "node:util";
import {mkdirSync} from "node:fs";
import {expect,test} from "@playwright/test";
import {login,state,uploadJob,waitJob} from "./helpers";

test("CPU compound scan switches reference without losing selected region",async({page},info)=>{
  const s=state();
  const file=info.outputPath("combined.png");
  await promisify(execFile)("../.venv/bin/python",["-c",`
from pathlib import Path
import sys
sys.path.insert(0,"..")
from tools.evaluate_combined_scans import samples
Path(sys.argv[1]).write_bytes(next(data for name,data,_ in samples("development") if name=="0-tilt_motion_stamp"))
`,file]);
  const id=await uploadJob(s.keys.operator,file,{native_text:"off",languages:"auto",dpi:250,
    scan_recovery:true,schema:{template:"purchase_contract"}});
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  await login(page,s.keys.reviewer);
  await page.goto(s.base+"/app/#/jobs/"+id);
  await page.locator(".deskew-trigger").click();
  const dialog=page.locator(".scan-compare");
  const steps=dialog.locator(".recovery-steps strong");
  await expect(steps).toHaveText([/red seal/,/Horizontal motion/,/Deskew/]);
  await page.keyboard.press("Escape");
  await page.getByRole("button",{name:"中文"}).click();
  await page.locator(".deskew-trigger").click();
  const select=dialog.locator("select");
  const value=await select.locator("option",{hasText:"东方运输"}).first().getAttribute("value");
  await select.selectOption(value!);
  await dialog.locator(".scan-controls button").click();
  const shapes=dialog.locator("polygon");
  await expect(shapes).toHaveCount(2);
  const left=await shapes.first().getAttribute("points");
  const right=await shapes.last().getAttribute("points");
  expect(left).not.toEqual(right);
  const dir=info.outputPath("comparison");
  mkdirSync(dir,{recursive:true});
  await page.screenshot({path:dir+"/combined-zh.png"});
  await dialog.getByRole("button",{name:"仅纠偏",exact:true}).click();
  await expect(dialog.locator("figure").first()).toContainText("保留印章和笔迹");
  await expect(shapes.first()).toHaveAttribute("points",right!);
  await expect(select).toHaveValue(value!);
  await expect(dialog.locator(".scan-controls button")).toHaveAttribute("aria-pressed","true");
  await page.screenshot({path:dir+"/aligned-zh.png"});
  await dialog.getByRole("button",{name:"扫描原图",exact:true}).click();
  await expect(shapes.first()).toHaveAttribute("points",left!);
  await expect(shapes.last()).toHaveAttribute("points",right!);
  await page.keyboard.press("Escape");
  await expect(dialog).toHaveCount(0);
  await page.locator(".field-name").filter({hasText:"party_a"}).click();
  await expect(page.locator(".detail")).toContainText("逐字核对公司名称");
  await page.goto(s.base+"/app/#/jobs/"+id+"/reviews");
  await page.getByRole("button",{name:"party_a",exact:true}).click();
  await expect(page.locator(".review-panel")).toContainText("逐字核对公司名称");
});

test("CPU seal contrast links corrected text, seal bounds and the original",async({page},info)=>{
  const s=state();
  const file=info.outputPath("seal.png");
  await promisify(execFile)("../.venv/bin/python",["-c",`
from pathlib import Path
import sys
sys.path.insert(0,"..")
from tools.evaluate_combined_scans import samples
Path(sys.argv[1]).write_bytes(next(data for name,data,_ in samples("confirmation") if name=="0-stamp_tilt_motion"))
`,file]);
  const id=await uploadJob(s.keys.operator,file,{native_text:"off",languages:"auto",dpi:250,
    scan_recovery:true,schema:{template:"purchase_contract"}});
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  await login(page,s.keys.reviewer);
  await page.goto(s.base+"/app/#/jobs/"+id);
  await page.getByRole("button",{name:"中文"}).click();
  await page.locator(".deskew-trigger").click();
  const dialog=page.locator(".scan-compare");
  await expect(dialog.locator(".recovery-steps strong")).toHaveText([/红章/,/横向/,/章下对比度/,/纠偏/]);
  const dir="../docs/audit/evidence/phase-57/web";
  mkdirSync(dir,{recursive:true});
  const seal=dialog.locator(".scan-seal");
  await seal.getByRole("button",{name:"核对章区"}).click();
  const shapes=dialog.locator("polygon");
  await expect(shapes).toHaveCount(2);
  const box=await shapes.first().getAttribute("points");
  expect(box).not.toEqual(await shapes.last().getAttribute("points"));
  await expect(dialog.locator("image").first()).toBeVisible();
  await page.screenshot({path:dir+"/seal-zh.png"});
  const line=seal.getByRole("button",{name:/天地商贸有限公司/});
  await line.click();
  await expect(line).toHaveAttribute("aria-pressed","true");
  await expect(dialog.locator("option:checked")).toContainText("天地商贸有限公司");
  const focus=await shapes.first().getAttribute("points");
  const projected=await shapes.last().getAttribute("points");
  expect(focus).not.toEqual(box);
  expect(focus).not.toEqual(projected);
  await dialog.getByRole("button",{name:"仅纠偏",exact:true}).click();
  await expect(shapes.first()).toHaveAttribute("points",projected!);
  await expect(line).toHaveAttribute("aria-pressed","true");
  await page.screenshot({path:dir+"/name-zh.png"});
  await dialog.getByRole("button",{name:"扫描原图",exact:true}).click();
  await expect(shapes.first()).toHaveAttribute("points",focus!);
  await page.keyboard.press("Escape");
  await page.locator(".field-name").filter({hasText:"party_b"}).click();
  await expect(page.locator(".detail")).toContainText("逐字核对公司名称");
});

test("CPU seal upgrade preserves the old view and targets the new revision",async({page},info)=>{
  const s=state();
  const file=info.outputPath("previous.png");
  await promisify(execFile)("../.venv/bin/python",["-c",`
from pathlib import Path
import sys
sys.path.insert(0,"..")
from tools.evaluate_combined_scans import samples
Path(sys.argv[1]).write_bytes(next(data for name,data,_ in samples("development") if name=="0-stamp_motion"))
`,file]);
  const key=s.keys.operator;
  const id=await uploadJob(key,file,{native_text:"off",languages:"auto",scan_recovery:true,
    scan_recovery_version:"scan-recovery-v2",schema:{template:"purchase_contract"}});
  expect(await waitJob(key,id)).toBe("succeeded");
  await login(page,key);
  const route=s.base+"/app/#/jobs/";
  const trigger=page.locator(".deskew-trigger");
  const dialog=page.locator(".scan-compare");
  await page.goto(route+id);
  await trigger.click();
  await expect(dialog.locator(".scan-seal")).toHaveCount(0);
  const response=page.waitForResponse(r=>r.request().method()==="POST"&&r.url().endsWith("/deskew"));
  await dialog.getByRole("button",{name:"Reprocess document with v5"}).click();
  const result=await response;
  expect(result.status()).toBe(202);
  const {job_id}=await result.json();
  expect(job_id).not.toBe(id);
  expect(await waitJob(key,job_id)).toBe("succeeded");
  await page.goto(route+job_id);
  await trigger.click();
  await expect(dialog.locator(".scan-seal")).toHaveCount(1);
  await expect(dialog.locator(".scan-recover")).toHaveCount(0);
  await page.keyboard.press("Escape");
  await page.goto(route+id);
  await trigger.click();
  await expect(dialog.locator(".scan-seal")).toHaveCount(0);
});

test("CPU v5 restores stamped scans tilted after vertical motion",async({page},info)=>{
  const s=state();
  const file=info.outputPath("tilted.png");
  await promisify(execFile)("../.venv/bin/python",["-c",`
from pathlib import Path
import sys
sys.path.insert(0,"..")
from tools.evaluate_aligned_seals import samples
Path(sys.argv[1]).write_bytes(next(data for name,data,_ in samples("holdout") if name=="7-vertical"))
`,file]);
  const id=await uploadJob(s.keys.operator,file,{native_text:"off",languages:"auto",dpi:250,
    scan_recovery:true,schema:{template:"purchase_contract"}});
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  await login(page,s.keys.reviewer);
  await page.goto(s.base+"/app/#/jobs/"+id);
  await page.getByRole("button",{name:"中文"}).click();
  await page.locator(".deskew-trigger").click();
  const dialog=page.locator(".scan-compare");
  await expect(dialog.locator(".recovery-steps strong")).toHaveText([/红章/,/纠偏/,/纵向运动.*15/,/半覆盖红墨核验通过.*1032/]);
  await dialog.locator(".scan-seal").getByRole("button",{name:"核对章区"}).click();
  const dir="../docs/audit/evidence/phase-61/web";
  mkdirSync(dir,{recursive:true});
  await page.screenshot({path:dir+"/aligned-zh.png"});
});
