import {execFileSync} from "node:child_process";
import {mkdirSync} from "node:fs";
import {expect,test} from "@playwright/test";
import {login,state,uploadJob,waitJob} from "./helpers";

test("CPU contract shows literal role and both signature sources", async ({page},info) => {
  const s=state();
  const file=info.outputPath("contract.pdf");
  execFileSync("../.venv/bin/python",["-c",`
from pathlib import Path
import sys
sys.path.insert(0,"..")
from tools.evaluate_contract_layouts import contract
Path(sys.argv[1]).write_bytes(contract(["甲方（采购方）：测试采购有限公司","乙方（供应商）：示例销售有限公司","甲方签字人：张明","乙方签字人：李娜"],"HT-2025-0022"))
`,file]);
  const id=await uploadJob(s.keys.operator,file,{schema:{template:"purchase_contract"},languages:"auto",native_text:"off",dpi:250});
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  await login(page,s.keys.reviewer);
  await page.goto(s.base+"/app/#/jobs/"+id);
  await page.locator(".field-name").filter({hasText:"party_a"}).click();
  const lines=page.locator(".source-lines");
  await expect(lines).toContainText("采购方");
  await expect(lines.locator("mark")).toHaveText("测试采购有限公司");
  await page.locator(".field-name").filter({hasText:"signer"}).click();
  await expect(lines).toContainText("Compare source lines");
  await expect(lines.locator("mark")).toHaveText(["张明","李娜"]);
  await page.getByRole("button",{name:"中文"}).click();
  const second=lines.getByRole("button").nth(1);
  await second.click();
  await expect(second).toHaveAttribute("data-current","true");
  await expect(lines.getByRole("button").first()).toHaveAttribute("data-current","false");
  await expect(second).toContainText("当前定位");
  const dir="../docs/audit/evidence/phase-55/web";
  mkdirSync(dir,{recursive:true});
  await lines.evaluate(el=>el.scrollIntoView({block:"center"}));
  await page.mouse.move(10,10);
  await lines.evaluate(el => Promise.all(el.getAnimations({subtree:true}).map(a => a.finished)));
  await page.screenshot({path:dir+"/sources-zh.png"});
  await lines.getByRole("button").first().click();
  await expect(second).toHaveAttribute("data-current","false");
});

test("CPU low word scores open the original name at the observed word", async ({page},info) => {
  const s=state();
  const file=info.outputPath("name.png");
  execFileSync("../.venv/bin/python",["-c",`
from pathlib import Path
import sys
sys.path.insert(0,"..")
from tools.evaluate_line_repairs import cohort
Path(sys.argv[1]).write_bytes(next(data for name,data,_ in cohort("holdout") if name=="1-clear"))
`,file]);
  const id=await uploadJob(s.keys.operator,file,{schema:{template:"purchase_contract"},languages:"auto",native_text:"off",scan_recovery:true,dpi:250});
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  await login(page,s.keys.reviewer);
  await page.goto(s.base+"/app/#/jobs/"+id+"/reviews");
  await page.getByRole("button",{name:"party_a",exact:true}).click();
  const panel=page.locator(".review-panel");
  await expect(panel).toContainText("low OCR scores");
  await expect(panel.locator(".name-words")).toHaveCount(0);
  await panel.getByRole("button",{name:"Load evidence"}).click();
  const words=panel.locator(".name-words button");
  await expect(words).toHaveText(["人","达"]);
  await page.getByRole("button",{name:"中文"}).click();
  await words.first().click();
  await expect(page.locator(".evidence-lens")).toBeInViewport();
  await expect(panel).toContainText("识别分偏低");
  const diff=panel.locator(".name-reread");
  await expect(diff.locator("mark")).toHaveText(["人","飞"]);
  await expect(diff.locator("strong")).toHaveText(["人达电气有限公司","飞达电气有限公司"]);
  await diff.getByRole("button").first().click();
  await expect(page.locator(".evidence-lens")).toBeInViewport();
  await diff.evaluate(el=>el.scrollIntoView({block:"center"}));
  const dir="../docs/audit/evidence/phase-61/web";
  mkdirSync(dir,{recursive:true});
  await page.screenshot({path:dir+"/word-zh.png"});
  await diff.getByRole("button").last().click();
  await expect(panel.locator('input[id^="rv-value-"],textarea[id^="rv-value-"]')).toHaveValue("飞达电气有限公司");
});

test("CPU conflicting contract numbers highlight distinct digits across pages", async ({page},info)=>{
  const s=state();
  const file=info.outputPath("ids.pdf");
  execFileSync("../.venv/bin/python",["-c",`
from pathlib import Path
import sys
sys.path.insert(0,"..")
from tools.evaluate_contract_layouts import contract
import pypdfium2 as pdf
out=pdf.PdfDocument.new()
for number in ["HT-2035-1269","HT-2035-1289"]:
    source=pdf.PdfDocument(contract(["委托方（甲方）：星辰设备有限公司","受托方（乙方）：晨光机械有限公司"],number))
    out.import_pages(source)
    source.close()
out.save(sys.argv[1])
out.close()
`,file]);
  const id=await uploadJob(s.keys.operator,file,{schema:{template:"purchase_contract"},languages:"auto",native_text:"off",dpi:250});
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  await login(page,s.keys.reviewer);
  await page.goto(s.base+"/app/#/jobs/"+id);
  await page.getByRole("button",{name:"中文"}).click();
  await page.locator(".field-name").filter({hasText:"contract_no"}).click();
  const lines=page.locator(".source-lines");
  await expect(lines.locator(".field-diff")).toHaveText(["6","8"]);
  await lines.getByRole("button").last().click();
  await expect(lines.getByRole("button").last()).toHaveAttribute("data-current","true");
  const dir="../docs/audit/evidence/phase-61/web";
  mkdirSync(dir,{recursive:true});
  await page.screenshot({path:dir+"/number-zh.png"});
});

test("CPU missing amount suggests a middle page without selecting evidence", async ({page},info)=>{
  const s=state();
  const file=info.outputPath("clues.pdf");
  execFileSync("../.venv/bin/python",["-c",`
from pathlib import Path
import sys
sys.path.insert(0,"..")
from tools.evaluate_contract_layouts import Canvas,A4,draw_text
doc=Canvas(sys.argv[1],pagesize=A4,invariant=1)
for lines in [
  ["采购合同","合同编号：HT-2038-5523","甲方：春山机械有限公司","乙方：晨光设备有限公司","签约日期：2026年12月3日"],
  ["支付方式","人民币 12345.00 元","税率 6%"],
  ["费用说明","支付方式：银行转账"]]:
    for i,line in enumerate(lines):
        draw_text(doc,54,765-i*47,line,15)
    doc.showPage()
doc.save()
`,file]);
  const id=await uploadJob(s.keys.operator,file,{schema:{template:"purchase_contract"},languages:"auto",native_text:"off",dpi:250});
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  await login(page,s.keys.reviewer);
  await page.goto(s.base+"/app/#/jobs/"+id+"/reviews");
  await page.getByRole("button",{name:"amount",exact:true}).click();
  const panel=page.locator(".review-panel");
  const clue=panel.locator(".page-clues button").first();
  await expect(clue).toContainText("人民币");
  await clue.click();
  await expect(panel.locator(".source-search input[type=number]")).toHaveValue("2");
  await expect(panel.locator(".hits")).toContainText("12345");
  await expect(panel.getByLabel("Corrected value")).toHaveValue("");
  await page.getByRole("button",{name:"中文"}).click();
  const select=panel.getByRole("button",{name:"选为补录依据"});
  await expect(select).toHaveCount(1);
  const dir="../docs/audit/evidence/phase-63/web";
  mkdirSync(dir,{recursive:true});
  await expect(page.locator(".evidence-lens")).toBeInViewport();
  await panel.locator(".page-clues").evaluate(el=>el.scrollIntoView({block:"start"}));
  await expect(select).toBeInViewport();
  await page.screenshot({path:dir+"/clues-zh.png"});
  await select.click();
  await expect(select).toHaveCount(0);
  await panel.locator(".source-search input[type=number]").fill("1");
  await expect(panel.locator(".hits")).toHaveCount(0);
});

test("CPU service fee is checked without filling a contract total", async ({page},info)=>{
  const s=state();
  const file=info.outputPath("fee.pdf");
  execFileSync("../.venv/bin/python",["-c",`
import sys
sys.path.insert(0,"..")
from tools.evaluate_contract_layouts import Canvas,A4,draw_text
doc=Canvas(sys.argv[1],pagesize=A4,invariant=1)
for i,line in enumerate(["采购合同","合同金额说明","服务费用人民币伍万元整（￥50000","元），其中不含税金额为人民币肆万元整（￥40000元）。","50%合同价款，即人民币贰万伍仟元整（￥25000.00元）"]):
    draw_text(doc,54,765-i*34,line,15)
doc.showPage()
doc.save()
`,file]);
  const id=await uploadJob(s.keys.operator,file,{schema:{template:"purchase_contract"},languages:"auto",dpi:200});
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  await login(page,s.keys.reviewer);
  await page.goto(s.base+"/app/#/jobs/"+id+"/reviews");
  await page.getByRole("button",{name:"amount",exact:true}).click();
  const panel=page.locator(".review-panel");
  await panel.locator(".page-clues button").filter({hasText:"Check service fee"}).click();
  const reading=panel.locator(".fee-reading");
  await expect(reading).toContainText("Words match figures");
  await expect(reading).toContainText("伍万元整");
  await expect(reading).toContainText("50000");
  await expect(panel.getByLabel("Corrected value")).toHaveValue("");
  await page.getByRole("button",{name:"中文"}).click();
  await expect(reading).toContainText("请核对原件");
});

test("CPU reviewer can inspect two blank signature lines on one page independently",async ({page},info)=>{
  const s=state();
  const file=info.outputPath("signature-lines.pdf");
  execFileSync("../.venv/bin/python",["-c",`
from pathlib import Path
import sys
sys.path.insert(0,"..")
from tools.evaluate_contract_layouts import contract
Path(sys.argv[1]).write_bytes(contract(["双方签字后生效","甲方授权代表（签字）：","乙方授权代表（签字）："],"HT-2026-0099"))
`,file]);
  const id=await uploadJob(s.keys.operator,file,{schema:{template:"purchase_contract"},languages:"auto",native_text:"auto",dpi:200});
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  await login(page,s.keys.reviewer);
  await page.goto(s.base+"/app/#/jobs/"+id+"/reviews");
  await page.getByRole("button",{name:"signer",exact:true}).click();
  const panel=page.locator(".review-panel");
  const slots=panel.locator('.page-clues button[data-hint="slot"]');
  await expect(panel.locator('[data-hint="clause"]')).toHaveCount(1);
  await expect(slots).toHaveCount(2);
  for(const i of [1,0]){
    await expect(slots.nth(i)).toContainText("Signature line "+(i+1));
    await slots.nth(i).click();
    await expect(slots.nth(i)).toHaveAttribute("aria-pressed","true");
    await expect(slots.nth(1-i)).toHaveAttribute("aria-pressed","false");
    await expect(panel.getByLabel("Corrected value")).toHaveValue("");
    await expect(page.locator(".evidence-lens")).toContainText(i===0?"甲方":"乙方");
  }
  await page.getByRole("button",{name:"中文"}).click();
  await expect(slots.nth(1)).toContainText("签字栏 2");
  await page.screenshot({path:info.outputPath("signature-lines.png")});
});

test("CPU reviewer can inspect dates near signatures and check an earlier reference",async ({page},info)=>{
  const s=state();
  const file=info.outputPath("dates.pdf");
  execFileSync("../.venv/bin/python",["-c",`
from pathlib import Path
import sys
sys.path.insert(0,"..")
from tools.evaluate_contract_layouts import Canvas, A4, draw_text
c=Canvas(sys.argv[1],pagesize=A4,invariant=1)
for i,line in enumerate(["采购合同","甲方授权代表（签字）：","2025年03月01日","乙方授权代表（签字）：","2025年03月02日"]):
    draw_text(c,54,765-i*47,line,15)
c.showPage()
draw_text(c,54,765,"鉴于双方于2023年02月01日签订《原合同》",15)
c.showPage()
c.save()
`,file]);
  const id=await uploadJob(s.keys.operator,file,{schema:{template:"purchase_contract"},languages:"auto",native_text:"auto",dpi:200});
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  await login(page,s.keys.reviewer);
  await page.goto(s.base+"/app/#/jobs/"+id+"/reviews");
  await page.getByRole("button",{name:"sign_date",exact:true}).click();
  const panel=page.locator(".review-panel");
  const slots=panel.locator(".page-clues button");
  await expect(slots).toHaveCount(3);
  for(const i of [1,0]){
    await expect(slots.nth(i)).toContainText("Date near signature "+(i+1));
    await slots.nth(i).click();
    await expect(slots.nth(i)).toHaveAttribute("aria-pressed","true");
    await expect(slots.nth(1-i)).toHaveAttribute("aria-pressed","false");
    await expect(panel.getByLabel("Corrected value")).toHaveValue("");
    await expect(page.locator(".evidence-lens")).toContainText(i===0?"03月01日":"03月02日");
  }
  await page.getByRole("button",{name:"中文"}).click();
  await expect(slots.nth(1)).toContainText("签字栏附近日期 2");
  await page.screenshot({path:info.outputPath("dates.png")});
  await expect(slots.nth(2)).toContainText("正文提及签约日期");
  await slots.nth(2).click();
  await expect(page.locator(".evidence-lens")).toContainText("2023年02月01日");
});
