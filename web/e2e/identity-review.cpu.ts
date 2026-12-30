import {writeFileSync} from "node:fs";
import {execFileSync} from "node:child_process";
import {expect,test} from "@playwright/test";
import type {JobResult} from "../src/api/types";
import {api,login,state,uploadJob,waitJob} from "./helpers";

test("inspect party references and dates without changing either batch document",async({page},info)=>{
  const s=state(),ids:string[]=[];
  for(const n of [1,2]){
    const file=info.outputPath("identity-"+n+".pdf");
    execFileSync("../.venv/bin/python",["-c",`
from reportlab.pdfgen.canvas import Canvas
from omniocr.data_factory.synth import draw_text
from sys import argv
pdf=Canvas(argv[1],pagesize=(600,460),invariant=1)
pdf.setFillColorRGB(.03,.21,.22)
draw_text(pdf,36,401,"采购合同    /    编号核对",20)
pdf.line(36,381,555,381)
draw_text(pdf,36,338,"甲方合同编号：A-508；乙方合同编码：B-806",17)
draw_text(pdf,36,288,"本合同编号：KJ-806-0"+argv[2],18)
draw_text(pdf,36,239,"合同总价：68000元",17)
draw_text(pdf,36,182,"乙方签订日期：2028年12月18日",17)
draw_text(pdf,36,130,"本合同签订日期：2028年12月20日",17)
draw_text(pdf,36,40,"演示样张    /    双方签署",12)
pdf.showPage()
pdf.save()
`,file,String(n)]);
    const id=await uploadJob(s.keys.operator,file,{schema:{template:"purchase_contract"},native_text:"auto",
      engines:["E09"],languages:"chi_sim",mode:"audit",dpi:200,repair:"auto",high_res_roi:true},"identity-batch-94");
    ids.push(id);
    expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  }
  const read=(id:string)=>api<JobResult>(s.keys.operator,"GET","/api/v1/jobs/"+id+"/result?view=extracted");
  const initial=await Promise.all(ids.map(read));
  initial.forEach((job,i)=>{
    const code=job.fields.find(f=>f.name==="contract_no");
    expect(code).toMatchObject({normalized:"KJ-806-0"+(i+1),disposition:"needs_review"});
    expect(code?.alternatives.filter(a=>a.party_only).map(a=>a.raw)).toEqual(["A-508","B-806"]);
    expect(job.fields.find(f=>f.name==="sign_date")).toMatchObject({normalized:"2028-12-20",disposition:"needs_review"});
  });
  await login(page,s.keys.reviewer);
  await page.goto(s.base+"/app/#/jobs/"+ids[0]+"/timeline");
  await page.locator(".critical-checks button[title=contract_no]").click();
  await page.getByRole("button",{name:"中文"}).click();
  const roles=page.locator(".detail .source-reading .identity-role");
  await expect(roles).toHaveText(["当前取值","单方编号","单方编号"]);
  await roles.nth(2).click();
  await expect(page.locator(".detail .source-reading button[data-current=true] mark")).toHaveText("B-806");
  await roles.first().evaluate(el=>el.scrollIntoView({block:"center"}));
  await page.screenshot({path:info.outputPath("identity.png")});
  await page.goto(s.base+"/app/#/jobs/"+ids[1]);
  await page.locator(".field-name .mono").filter({hasText:/^sign_date$/}).click();
  await expect(roles).toHaveText(["当前取值","单方签署"]);
  for(const [i,id] of ids.entries())expect((await read(id)).fields).toEqual(initial[i]!.fields);
});

test("scanned cover and signature page retain separate references across local OCR engines",async({},info)=>{
  test.skip(!process.env.OMNIOCR_E2E_PPV5,"Requires local PP-OCRv5 models");
  const s=state(),file=info.outputPath("two-pages.pdf");
  execFileSync("../.venv/bin/python",["-c",`
from reportlab.pdfgen.canvas import Canvas
from omniocr.data_factory.synth import draw_text
from sys import argv
pdf=Canvas(argv[1],pagesize=(540,420),invariant=1)
for lines in [
 ["采购合同","甲方合同编号：KP-588-316","本合同编号：KJ-2068-085","合同含税总价：19300.00元"],
 ["双方签章","乙方签订日期：2029年3月15日","本合同签订日期：2029年3月18日"]]:
    pdf.setFillColorRGB(.03,.21,.22)
    pdf.line(40,332,490,332)
    for i,line in enumerate(lines):
        draw_text(pdf,40,360-i*79,line,19)
    pdf.showPage()
pdf.save()
`,file]);
  const id=await uploadJob(s.keys.operator,file,{schema:{template:"purchase_contract"},native_text:"off",
    engines:["E10","E09"],languages:"chi_sim",mode:"audit",dpi:200,repair:"auto",high_res_roi:true});
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  const result=await api<JobResult>(s.keys.operator,"GET","/api/v1/jobs/"+id+"/result?view=extracted");
  writeFileSync(info.outputPath("demo.json"),JSON.stringify(result));
  for(const [key,value,other,p] of [
    ["contract_no","KJ-2068-085","KP-588-316",0],
    ["sign_date","2029-03-18","2029-03-15",1],
  ] as const){
    const field=result.fields.find(f=>f.name===key);
    expect(field).toMatchObject({normalized:value,disposition:"needs_review"});
    expect(field?.evidence[0]?.page_index).toBe(p);
    expect(field?.alternatives.some(a=>a.party_only && a.value===other)).toBeTruthy();
    expect(field?.reasons).toContain("FIELD_CONFLICT");
    const engines=new Set(result.document.candidates?.filter(c=>c.page_index===p).map(c=>c.engine_id));
    expect(engines.has("E09") && engines.has("E10")).toBeTruthy();
  }
});
