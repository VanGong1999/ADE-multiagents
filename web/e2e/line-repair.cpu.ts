import {execFile} from "node:child_process";
import {mkdirSync} from "node:fs";
import {promisify} from "node:util";
import {expect,test} from "@playwright/test";
import {login,macTesseract555,state,waitJob} from "./helpers";

test("CPU batch line repair separates recovered names from amount drafts",async({page,browser},info)=>{
  const s=state();
  const dir="../docs/audit/evidence/phase-60/web";
  mkdirSync(dir,{recursive:true});
  const files=[info.outputPath("amount.png"),info.outputPath("party.png")];
  await promisify(execFile)("../.venv/bin/python",["-c",`
from pathlib import Path
import sys
sys.path.insert(0,"..")
from tools.evaluate_seal_contrast import cases
paths=dict(zip(("0-clear","2-tilted"),sys.argv[1:],strict=True))
for name,data,_ in cases("holdout"):
    if name in paths:
        Path(paths[name]).write_bytes(data)
`,...files]);
  await login(page,s.keys.operator);
  await page.locator("nav a",{hasText:"Import"}).click();
  await page.locator("#up-file").setInputFiles(files);
  await page.locator("#up-schema").selectOption("purchase_contract");
  await page.locator("#up-layer").selectOption("off");
  await page.locator("#up-language").selectOption("auto");
  await page.locator("#up-recovery").check();
  await page.getByRole("button",{name:"Submit",exact:true}).click();
  const jobs=page.getByTestId("upload-queue").locator("code.mono");
  await expect(jobs).toHaveCount(2);
  const ids=await jobs.allTextContents();
  for(const id of ids)expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  await page.goto(s.base+"/app/#/jobs/"+ids[0]+"/timeline");
  await page.getByRole("button",{name:"Verify run evidence"}).click();
  const proof=page.locator(".trace-raster");
  await expect(proof).toContainText(/Verified [2-9][0-9]* OCR image inputs/);
  await expect(proof).toHaveAttribute("data-error","false");
  await page.getByRole("button",{name:"中文"}).click();
  await proof.evaluate(el=>el.scrollIntoView({block:"center"}));
  await page.screenshot({path:dir+"/verified-zh.png"});
  const reviewer=await browser.newPage({viewport:{width:1440,height:900}});
  try{
    await login(reviewer,s.keys.reviewer);
    await reviewer.goto(s.base+"/app/#/jobs/"+ids[1]+"/timeline");
    await reviewer.locator('details[data-node="repair"] > summary').click();
    const row=reviewer.locator(".repair-attempt").filter({has:reviewer.locator(".repair-line-check")});
    if(macTesseract555()){
      // Native 5.5.5 already reads the complete party. A recovery claim would be spurious.
      await expect(row).toHaveCount(0);
      await reviewer.getByRole("button",{name:"中文"}).click();
    }else{
      await expect(row).toContainText("The full role and company name were recovered");
      await expect(row).toContainText("2 →");
      await expect(row.locator(".roi-receipt")).toContainText("Contract line resampling");
      await expect(row.locator(".roi-receipt")).toContainText("Response recorded");
      await expect(row).not.toContainText("远大运输");
      await row.getByRole("button",{name:"Show reread area"}).click();
      await expect(reviewer.locator(".wb-canvas rect.repair-target")).toBeVisible();
      await reviewer.getByRole("button",{name:"中文"}).click();
      await row.evaluate(el=>el.scrollIntoView({block:"center"}));
      await reviewer.screenshot({path:dir+"/party-zh.png"});
    }
    await reviewer.goto(s.base+"/app/#/jobs/"+ids[1]+"/reviews");
    await reviewer.getByRole("button",{name:"party_b",exact:true}).click();
    const panel=reviewer.locator(".review-panel");
    await expect(panel).toContainText("远大运输有限公司");
    await expect(panel).toContainText("逐字核对公司名称");
    await reviewer.getByRole("button",{name:"English"}).click();
    await reviewer.goto(s.base+"/app/#/jobs/"+ids[0]+"/reviews");
    await reviewer.getByRole("button",{name:"amount",exact:true}).click();
    await panel.getByRole("button",{name:"Load evidence"}).click();
    const draft=panel.locator(".amount-reread");
    await expect(draft.locator("mark")).toHaveText("L");
    await expect(draft).toContainText("18,600.00");
    await expect(panel.getByLabel("Corrected value")).toHaveValue("");
    await draft.getByRole("button",{name:"Locate reread"}).click();
    await reviewer.getByRole("button",{name:"Source loupe"}).click();
    await expect(reviewer.locator(".evidence-lens")).toBeInViewport();
    await reviewer.getByRole("button",{name:"中文"}).click();
    await draft.evaluate(el=>el.scrollIntoView({block:"center"}));
    await reviewer.screenshot({path:dir+"/amount-zh.png"});
    await reviewer.getByRole("button",{name:"English"}).click();
    await draft.getByRole("button",{name:"Use reread as draft"}).click();
    await expect(panel.getByLabel("Corrected value")).toHaveValue("18600.00");
    await expect(panel.getByRole("button",{name:"Accept",exact:true})).toBeDisabled();
  }finally{await reviewer.close();}
});
