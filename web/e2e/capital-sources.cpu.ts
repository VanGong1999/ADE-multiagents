import {execFileSync} from "node:child_process";
import {expect,test} from "@playwright/test";
import type {JobResult} from "../src/api/types";
import {api,login,state,uploadJob,waitJob} from "./helpers";

test("trace a written price and inspect both OCR observations without changing the batch",async({page},info)=>{
  test.skip(!process.env.OMNIOCR_E2E_PPV5,"Requires local PP-OCRv5 models");
  const s=state(), ids:string[]=[];
  for(const [n,price] of ["本合同含税总价为人民币（大写）陆万伍仟元整。","合同价税合计：人民币（大写）伍万元整"].entries()){
    const file=info.outputPath("cost-"+n+".pdf");
    execFileSync("../.venv/bin/python",["-c",`
from reportlab.pdfgen.canvas import Canvas
from omniocr.data_factory.synth import draw_text
from sys import argv
pdf=Canvas(argv[1],pagesize=(600,460),invariant=1)
pdf.setFillColorRGB(.03,.21,.22)
draw_text(pdf,36,397,"采购合同   /   结算说明",20)
pdf.line(36,377,550,377)
draw_text(pdf,36,318,"合同编号：KJ-2068-00"+argv[3],20)
draw_text(pdf,36,250,argv[2],19)
draw_text(pdf,36,182,"签订日期：2028年10月27日",19)
draw_text(pdf,36,40,"演示样张   /   含税金额",12)
pdf.showPage()
pdf.save()
`,file,price,String(n)]);
    const id=await uploadJob(s.keys.operator,file,{
      schema:{template:"purchase_contract"},native_text:n?"off":"auto",engines:n?["E10","E09"]:["E09"],
      languages:"chi_sim",mode:"audit",dpi:200,repair:"auto",high_res_roi:true
    },"capital-source-audit-93");
    ids.push(id);
    expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  }
  const read=(id:string)=>api<JobResult>(s.keys.operator,"GET","/api/v1/jobs/"+id+"/result?view=extracted");
  const first=await read(ids[0]!);
  const total=first.fields.find(f=>f.name==="amount");
  expect(total).toMatchObject({normalized:"65000.00",raw:"陆万伍仟元整",disposition:"needs_review"});
  expect(total?.reasons).toContain("CNY_WORDS_ONLY");
  const second=await read(ids[1]!);
  expect(second.fields.find(f=>f.name==="amount")).toMatchObject({normalized:"50000.00",disposition:"needs_review"});
  expect(second.fields.find(f=>f.name==="sign_date")?.normalized).toBe("2028-10-27");
  expect(second.fields.find(f=>f.name==="contract_no")?.normalized).toBe("KJ-2068-001");
  await login(page,s.keys.reviewer);
  await page.goto(s.base+"/app/#/jobs/"+ids[0]+"/timeline");
  await expect(page.locator(".critical-checks button[title=amount]")).toContainText("From words");
  await page.locator(".critical-checks button[title=amount]").click();
  await expect(page.locator(".detail")).toContainText("Converted from written CNY only");
  await page.goto(s.base+"/app/#/jobs/"+ids[1]);
  await page.locator(".field-name .mono").filter({hasText:/^sign_date$/}).click();
  const rows=page.locator(".field-readings article button");
  await expect(rows).toHaveCount(2);
  await page.getByRole("button",{name:"中文"}).click();
  await rows.nth(1).click();
  await expect(rows.nth(1)).toHaveAttribute("data-selected","true");
  await expect(page.locator("tr[aria-selected=true] .field-name .mono")).toHaveText("sign_date");
  await rows.first().evaluate(el=>el.scrollIntoView({block:"center"}));
  await page.screenshot({path:info.outputPath("field-readings.png")});
  expect((await read(ids[1]!)).fields).toEqual(second.fields);
});
