import {execFileSync} from "node:child_process";
import {mkdirSync} from "node:fs";
import {expect,test} from "@playwright/test";
import {api,login,state,waitJob} from "./helpers";

test("CPU recovery compares two file variants and reprocesses from the original",async({page,browser},info)=>{
  const s=state();
  const files=[info.outputPath("motion.png"),info.outputPath("seal.png")];
  execFileSync("../.venv/bin/python",["-c",`
from pathlib import Path
from omniocr.data_factory import dataset as ds
import sys
for variant,path in zip(("motion_blur","stamp"),sys.argv[1:],strict=True):
    Path(path).write_bytes(ds._make(ds.PROFILES["augment12"][0],570001,variant)[0])
`,...files]);
  await login(page,s.keys.operator);
  await page.locator("nav a",{hasText:"Import"}).click();
  await page.locator("#up-file").setInputFiles(files);
  await page.locator("#up-schema").selectOption("purchase_contract");
  await page.locator("#up-layer").selectOption("off");
  await page.locator("#up-language").selectOption("auto");
  const recovery=page.locator("#up-recovery");
  await expect(recovery).not.toBeChecked();
  await recovery.check();
  await expect(page.locator("#up-deskew")).toBeChecked();
  await expect(page.locator("#up-deskew")).toBeDisabled();
  await page.getByRole("button",{name:"Submit",exact:true}).click();
  const queue=page.getByTestId("upload-queue");
  await expect(queue.locator("code.mono")).toHaveCount(2);
  const ids=await queue.locator("code.mono").allTextContents();
  for(const id of ids)expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  await expect(queue.locator(".deskew-link")).toHaveCount(2);
  await expect(queue.locator(".deskew-link").first()).toContainText("OCR variants on 1");
  await page.getByRole("button",{name:"中文"}).click();
  const dir="../docs/audit/evidence/phase-54/web";
  mkdirSync(dir,{recursive:true});
  const trigger=page.locator(".deskew-trigger");
  const dialog=page.locator(".scan-compare");
  for(const [i,id] of ids.entries()){
    await page.goto(s.base+"/app/#/jobs/"+id);
    await expect(trigger).toHaveText("扫描修复");
    await trigger.click();
    await expect(dialog.locator(".recovery-status")).toContainText(i?"半透明红章":"横向运动");
    await expect(dialog.locator("image")).toHaveCount(2);
    const select=dialog.locator("select");
    const amount=await select.locator("option",{hasText:"277,407.33"}).first().getAttribute("value");
    await select.selectOption(amount!);
    await dialog.locator(".scan-controls button").click();
    const shapes=dialog.locator("polygon");
    await expect(shapes).toHaveCount(2);
    expect(await shapes.first().getAttribute("points")).toBe(await shapes.last().getAttribute("points"));
    await page.screenshot({path:dir+(i?"/stamp-zh.png":"/motion-zh.png")});
    if(!i)await page.keyboard.press("Escape");
  }
  const reviewer=await browser.newPage({locale:"en-US"});
  try {
    const {batch_id}=await api<{batch_id:string}>(s.keys.operator,"GET","/api/v1/jobs/"+ids[0]);
    await login(reviewer,s.keys.reviewer);
    await reviewer.goto(s.base+"/app/#/reviews/batch/"+batch_id);
    await reviewer.locator(".inbox-entry",{hasText:"Amount"}).filter({hasText:"seal.png"}).first().click();
    await reviewer.getByRole("button",{name:"Load evidence"}).click();
    await reviewer.locator(".review-source .deskew-trigger").click();
    const readOnly=reviewer.locator(".scan-compare");
    await expect(readOnly.locator("svg image")).toHaveCount(2);
    await expect(readOnly.locator("polygon")).toHaveCount(2);
    await expect(readOnly.locator("footer")).toHaveCount(0);
    await expect(readOnly.locator(".recovery-status")).toContainText("red seal");
  }finally{await reviewer.close();}
  const rerun=async(button:string)=>{
    const response=page.waitForResponse(r=>r.request().method()==="POST"&&r.url().endsWith("/deskew"));
    await dialog.locator(button).click();
    const result=await response;
    expect(result.status()).toBe(202);
    const {job_id}=await result.json();
    expect(await waitJob(s.keys.operator,job_id)).toBe("succeeded");
    await trigger.click();
  };
  await rerun(".primary");
  await expect(dialog.locator(".recovery-status")).toHaveCount(0);
  await rerun(".scan-recover");
  await expect(dialog.locator(".recovery-status")).toContainText("半透明红章");
});
