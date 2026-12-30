import {writeFileSync} from "node:fs";
import {execFileSync} from "node:child_process";
import {test,expect} from "@playwright/test";
import {api,login,state,uploadJob,waitJob} from "./helpers";
import type {JobResult} from "../src/api/types";

test("verify a decimal amount across two native PDF lines, leave ambiguous sibling untouched",async({page,browser},info)=>{
  const s=state(),ids:string[]=[];
  for(const [i,digits] of ["645.37","6.45.37"].entries()){
    const file=info.outputPath("native-"+i+".pdf");
    execFileSync("../.venv/bin/python",["-c",`
from reportlab.pdfgen.canvas import Canvas
from omniocr.data_factory.synth import draw_text
from sys import argv
pdf=Canvas(argv[1],pagesize=(640,460),invariant=1)
pdf.setFillColorRGB(.02,.22,.19)
draw_text(pdf,32,400,"设备采购合同   /   价格条款",20)
pdf.line(32,380,603,380)
draw_text(pdf,32,327,"合同编号：PC-608-05"+argv[3],16)
draw_text(pdf,32,260,"4.5 本合同价格为人民币（大写）捌万柒仟陆佰肆拾伍元叁角柒分（￥87",15)
draw_text(pdf,32,233,argv[2]+"）（含税）。",15)
draw_text(pdf,32,65,"演示文档   /   对照两行原文",12)
pdf.showPage()
pdf.save()
`,file,digits,String(i)]);
    const id=await uploadJob(s.keys.operator,file,{
      schema:{template:"purchase_contract"},native_text:"auto",engines:["E09"],languages:"chi_sim",repair:"off"
    },"native-amount-95");
    expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
    ids.push(id);
  }
  const amount=async(id:string,view:string)=>(await api<JobResult>(s.keys.operator,"GET",
    "/api/v1/jobs/"+id+"/result?view="+view)).fields.find(f=>f.name==="amount");
  const raw=await amount(ids[0]!,"extracted"),other=await amount(ids[1]!,"extracted");
  expect(raw?.normalized).toBeNull();
  expect(other?.normalized).toBeNull();
  const second=await browser.newPage({viewport:{width:1440,height:900},locale:"en-US"});
  try{
    for(const [tab,key] of [[page,s.keys.reviewer],[second,s.keys.second!]] as const){
      await login(tab,key);
      await tab.goto(s.base+"/app/#/jobs/"+ids[0]+"/reviews");
      await tab.getByRole("button",{name:"amount",exact:true}).click();
      const panel=tab.locator(".review-panel");
      await panel.locator(".page-clues button").first().click();
      await expect(panel.getByLabel("Corrected value")).toHaveValue("");
      await panel.locator(".join-amount").click();
      await expect(panel.getByLabel("Corrected value")).toHaveValue("87645.37");
      await expect(panel.locator(".pair-verification")).toContainText("Both PDF lines");
      if(tab===page){
        await tab.getByRole("button",{name:"中文"}).click();
        const card=panel.locator(".joint-amount");
        await card.getByRole("button",{name:/小写续行/}).click();
        await expect(panel.locator(".hits li[data-current=true]")).toContainText("645.37");
        await card.evaluate(el=>el.scrollIntoView({block:"center"}));
        await tab.screenshot({path:info.outputPath("native-proof.png")});
      }
      const saved=tab.waitForResponse(r=>r.url().endsWith("/decisions"));
      await panel.getByRole("button",{name:tab===page?"更正":"Correct",exact:true}).click();
      expect((await (await saved).json()).status).toBe(tab===page?"awaiting_second_review":"resolved");
      if(tab===page)expect(await amount(ids[0]!,"reviewed")).toEqual(raw);
    }
    const result=await amount(ids[0]!,"reviewed");
    expect(result?.review?.amount_pair).toMatchObject({head:"￥87",tail:"645.37",value:"87645.37",verification:"native"});
    expect(result?.normalized).toBe("87645.37");
    expect(await amount(ids[0]!,"extracted")).toEqual(raw);
    expect(await amount(ids[1]!,"reviewed")).toEqual(other);
  }finally{await second.close();}
});

test("scan an ungrouped integer and inspect the two price rows without silently filling",async({page},info)=>{
  test.skip(!process.env.OMNIOCR_E2E_PPV5,"Requires local PP-OCRv5 models");
  const s=state(),file=info.outputPath("scanned-proof.pdf");
  execFileSync("../.venv/bin/python",["-c",`
from reportlab.pdfgen.canvas import Canvas
from omniocr.data_factory.synth import draw_text
from sys import argv
pdf=Canvas(argv[1],pagesize=(640,500),invariant=1)
pdf.setFillColorRGB(.02,.22,.19)
draw_text(pdf,34,425,"采购合同    /    价格条款",21)
pdf.line(34,402,597,402)
draw_text(pdf,34,339,"合同编号：HT-2058-124",17)
draw_text(pdf,34,248,"本合同价格为人民币（大写）柒万陆仟元整（￥76",20)
draw_text(pdf,34,218,"000）（含税）",20)
draw_text(pdf,34,55,"演示文档   /   跨行小写金额",13)
pdf.showPage()
pdf.save()
`,file]);
  const id=await uploadJob(s.keys.operator,file,{schema:{template:"purchase_contract"},native_text:"off",
    engines:["E10","E09"],languages:"chi_sim",mode:"audit",dpi:200,high_res_roi:true,repair:"auto"});
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  const result=await api<JobResult>(s.keys.operator,"GET","/api/v1/jobs/"+id+"/result?view=extracted");
  writeFileSync(info.outputPath("demo.json"),JSON.stringify(result));
  expect(result.fields.find(f=>f.name==="amount")?.normalized).toBeNull();
  await login(page,s.keys.reviewer);
  await page.goto(s.base+"/app/#/jobs/"+id+"/reviews");
  await page.getByRole("button",{name:"amount",exact:true}).click();
  const panel=page.locator(".review-panel");
  const query=page.waitForResponse(resp=>resp.url().endsWith("/evidence/query"));
  await panel.locator(".page-clues button").first().click();
  const receipt=await (await query).json();
  writeFileSync(info.outputPath("evidence.json"),JSON.stringify(receipt));
  const band=receipt.hits.find((h:{price_band?:unknown})=>h.price_band)?.price_band;
  expect(band?.engine).toBe("E10");
  expect(band?.digits).toBe("76\n000");
  expect(band?.computed).toBe("76000.00");
  await expect(panel.getByLabel("Corrected value")).toHaveValue("");
  await page.getByRole("button",{name:"中文"}).click();
  await expect(panel.locator(".price-band .figure-fragments")).toHaveText("76↵000");
  await panel.locator(".price-band").evaluate(el=>el.scrollIntoView({block:"center"}));
  await page.screenshot({path:info.outputPath("scanned-proof.png")});
});
