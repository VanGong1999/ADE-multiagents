import {randomUUID} from "node:crypto";
import {execFileSync} from "node:child_process";
import {expect,test} from "@playwright/test";
import {api,login,state,uploadJob,waitJob} from "./helpers";

test("bind both numeric lines through two reviewers and revisit the three original spans",async({page,browser},info)=>{
  const s=state(),file=info.outputPath("printed-amount.pdf");
  execFileSync("../.venv/bin/python",["-c",`
from reportlab.pdfgen.canvas import Canvas
from omniocr.data_factory.synth import draw_text
from sys import argv
pdf=Canvas(argv[1],pagesize=(590,480),invariant=1)
pdf.setFillColorRGB(.03,.21,.22)
draw_text(pdf,40,410,"采购合同  /  价款及支付",20)
pdf.line(40,394,545,394)
draw_text(pdf,40,344,"合同编号：DEMO-087",14)
draw_text(pdf,40,263,"3.2 本合同价格为人民币（大写）陆万贰仟伍佰捌拾元整（￥62,5",15)
draw_text(pdf,40,236,"80.00）（含税）。",15)
draw_text(pdf,40,40,"演示样张  /  跨行数字与审核依据",11)
pdf.showPage()
pdf.save()
`,file]);
  const id=await uploadJob(s.keys.operator,file,{
    schema:{template:"purchase_contract"},native_text:"auto",engines:["E09"],languages:"chi_sim",repair:"off"
  });
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  const url=s.base+"/app/#/jobs/"+id;
  const second=await browser.newPage({viewport:{width:1440,height:900},locale:"en-US"});
  try{
    for(const [tab,key] of [[page,s.keys.reviewer],[second,s.keys.second!]] as const){
      await login(tab,key);
      await tab.goto(url+"/reviews");
      await tab.getByRole("button",{name:"amount",exact:true}).click();
      const panel=tab.locator(".review-panel");
      await panel.locator(".page-clues button").first().click();
      const join=panel.getByRole("button",{name:"Select both lines and fill draft"});
      const edit=panel.getByLabel("Corrected value");
      await expect(edit).toHaveValue("");
      await join.click();
      await expect(edit).toHaveValue("62580.00");
      await expect(edit).toHaveAttribute("readonly","");
      if(tab===page){
        await panel.getByRole("button",{name:"Clear draft and return to lines"}).click();
        await expect(edit).toHaveValue("");
        await join.click();
        await expect(edit).toHaveValue("62580.00");
        await tab.getByRole("button",{name:"中文"}).click();
        const card=panel.locator(".joint-amount");
        await card.getByRole("button",{name:/小写续行/}).click();
        await expect(panel.locator(".hits li[data-current=true]")).toContainText("80.00");
        await card.evaluate(el=>el.scrollIntoView({block:"center"}));
        await page.screenshot({path:info.outputPath("joint-zh.png")});
      }
      const saved=tab.waitForResponse(r=>r.url().endsWith("/decisions"));
      await panel.getByRole("button",{name:tab===page?"更正":"Correct",exact:true}).click();
      expect((await (await saved).json()).status).toBe(tab===page?"awaiting_second_review":"resolved");
    }
    await second.reload();
    await login(second,s.keys.second!);
    await second.goto(url);
    await second.locator(".field-name .mono").filter({hasText:/^amount$/}).click();
    const accepted=second.locator(".joint-amount");
    await expect(accepted).toContainText("Reviewed amount across two lines");
    await accepted.getByRole("button",{name:/Figure continued/}).click();
    await expect(accepted.getByRole("button",{name:/Figure continued/})).toHaveAttribute("aria-pressed","true");
    await second.getByRole("button",{name:"中文"}).click();
    await accepted.locator(".joint-words").click();
    await expect(accepted.locator(".joint-words")).toHaveAttribute("aria-pressed","true");
    await accepted.evaluate(el=>el.scrollIntoView({block:"center"}));
    await second.screenshot({path:info.outputPath("accepted-zh.png")});
  }finally{ await second.close(); }
});

test("batch isolates joint drafts from a different file with a tax conflict",async({page,browser},info)=>{
  const s=state(),ids:string[]=[],batch=randomUUID();
  for(const [name,tax] of [["ok","2100"],["hold","3100"]] as const){
    const path=info.outputPath(name+".pdf");
    execFileSync("../.venv/bin/python",["-c",`
from reportlab.pdfgen.canvas import Canvas
from omniocr.data_factory.synth import draw_text
from sys import argv
pdf=Canvas(argv[1],pagesize=(700,498),invariant=1)
draw_text(pdf,44,400,"3.5 本合同价格为人民币（大写）伍万贰仟壹佰元整（￥52，",16)
draw_text(pdf,44,372,"100.00）（含税），其中不含税价为50000元，税额为${tax}元。",16)
pdf.showPage()
pdf.save()
`,path]);
    ids.push(await uploadJob(s.keys.operator,path,{
      schema:{template:"purchase_contract"},native_text:"auto",engines:["E09"],languages:"chi_sim",repair:"off"
    },batch));
  }
  for(const job of ids)expect(await waitJob(s.keys.operator,job)).toBe("succeeded");
  const {batch_id}=await api<{batch_id:string}>(s.keys.operator,"GET","/api/v1/jobs/"+ids[0]);
  const url=s.base+"/app/#/reviews/batch/"+batch_id;
  page.setDefaultTimeout(12000);
  await login(page,s.keys.reviewer);
  await page.goto(url);
  await page.locator("[data-focus=amount]").click();
  const entries=page.locator(".inbox-entry");
  await expect(entries).toHaveCount(2);
  const good=entries.filter({hasText:"ok.pdf"});
  const hold=entries.filter({hasText:"hold.pdf"});
  const panel=page.locator(".review-panel");
  const clue=panel.locator(".page-clues button").first();
  const joint=panel.locator(".join-amount");
  await good.click();
  await clue.click();
  await joint.click();
  await expect(panel.getByLabel("Corrected value")).toHaveValue("52100.00");
  await hold.click();
  await page.getByRole("dialog").getByRole("button",{name:"Confirm"}).click();
  await expect(hold).toHaveAttribute("aria-pressed","true");
  await expect(panel.getByLabel("Corrected value")).toHaveValue("");
  await clue.click();
  await expect(panel.locator(".split-check")).toBeVisible();
  await expect(joint).toHaveCount(0);
  await expect(panel.locator(".gross-tax[data-state=mismatch]")).toContainText("53100.00");
  await good.click();
  await clue.click();
  await joint.click();
  await panel.getByRole("button",{name:"Correct",exact:true}).click();
  await expect(page.locator(".inbox-done")).toBeVisible();
  const second=await browser.newPage({viewport:{width:1440,height:900},locale:"en-US"});
  try{
    second.setDefaultTimeout(12000);
    await login(second,s.keys.second!);
    await second.goto(url);
    await second.locator("[data-queue=second]").click();
    await expect(second.locator(".inbox-entry")).toHaveCount(1);
    await second.locator(".page-clues button").first().click();
    await second.locator(".join-amount").click();
    await second.getByRole("button",{name:"Correct",exact:true}).click();
    await expect(second.locator(".inbox-done")).toBeVisible();
    await second.reload();
    await login(second,s.keys.second!);
    await second.goto(s.base+"/app/#/jobs/"+ids[0]);
    await second.locator(".field-name .mono").filter({hasText:/^amount$/}).click();
    await expect(second.locator(".joint-amount")).toContainText("52100.00");
    await second.locator(".joint-words").click();
    await expect(second.locator(".joint-words")).toHaveAttribute("aria-pressed","true");
  }finally{await second.close();}
});
