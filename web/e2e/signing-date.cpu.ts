import {execFileSync} from "node:child_process";
import {expect,test} from "@playwright/test";
import {login,state,uploadJob,waitJob} from "./helpers";

test("paired regional scope explains the priority for every file in the batch",async({page})=>{
  const s=state();
  await page.route("**/api/v1/engines",async route=>{
    const response=await route.fetch(),body=await response.json();
    const cpu=body.engines.find((e:{id:string})=>e.id==="E09");
    body.engines=[cpu,{...cpu,id:"E02",default:false,name:"GLM-OCR",kind:"http_external",
      input_scope:"pinned_pdf_pages",pinned_dpi:250,price_bands:true,date_bands:true}];
    await route.fulfill({response,json:body});
  });
  await login(page,s.keys.operator);
  await page.locator("nav a",{hasText:"Import"}).click();
  await page.locator("#up-file").setInputFiles([s.files.invoice,s.files.small_amount!]);
  await page.locator("#up-engine").selectOption("multi");
  await expect(page.locator("#up-schema")).toHaveValue("purchase_contract");
  await expect(page.locator(".queue-dpi")).toHaveText(["250 DPI","250 DPI"]);
  await expect(page.getByText(/Prices take priority/)).toBeVisible();
  await page.getByRole("button",{name:"中文"}).click();
  await expect(page.getByText(/优先金额/)).toBeVisible();
});

test("date region preview links from ADE to scoped review without editing the date",async({page},info)=>{
  const s=state(),file=info.outputPath("dated.pdf");
  execFileSync("../.venv/bin/python",["-c",`
from reportlab.pdfgen.canvas import Canvas
from omniocr.data_factory.synth import draw_text
from sys import argv
pdf=Canvas(argv[1],pagesize=(560,490),invariant=1)
pdf.setFillColorRGB(.05,.21,.22)
draw_text(pdf,45,422,"采购合同  /  日期核对",19)
pdf.line(45,397,513,397)
for i,t in enumerate(["合同编号：DEMO-082","甲方：青山研究院","乙方：海滨科技有限公司","合同总价：52000.00元","交付日期：2026年6月15日","签订日期：2026年2月30日"]):
 draw_text(pdf,45,355-i*42,t,14)
draw_text(pdf,45,38,"公开样例   /   模拟复读",11)
pdf.showPage()
pdf.save()
`,file]);
  const id=await uploadJob(s.keys.operator,file,{
    schema:{template:"purchase_contract"},native_text:"auto",engines:["E09"],languages:"chi_sim",repair:"off"
  });
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  // Native PDF and review item are real. Simulate only the regional GLM response and trace link.
  await page.route("**/api/v1/jobs/*/trace",async route=>{
    const response=await route.fetch(),body=await response.json();
    const repair=body.nodes.find((node:{stage:string})=>node.stage==="repair");
    repair.quality_summary={...repair.quality_summary,date_pages:[0]};
    await route.fulfill({response,json:body});
  });
  await page.route("**/evidence/query",async route=>{
    const response=await route.fetch(),body=await response.json();
    for(const h of body.hits) if(h.text.includes("签订日期")){
      const top=Math.floor(h.polygon[0][1]);
      h.date_band={engine:"E02",region:[[0,top-50],[1440,top-50],[1440,top+160],[0,top+160]],
        status:"day",label:"签订日期",raw:"2026年2月20日",normalized:"2026-02-20"};
    }
    await route.fulfill({response,json:body});
  });
  await login(page,s.keys.reviewer);
  await page.goto(s.base+"/app/#/jobs/"+id+"/timeline");
  await page.getByRole("button",{name:"Review signing date",exact:true}).click();
  const panel=page.locator(".review-panel");
  await panel.getByRole("button",{name:"Load evidence"}).click();
  const card=panel.locator(".date-band");
  await expect(card).toContainText("Single reading");
  await expect(card).toContainText("2026-02-20");
  await expect(panel).toContainText("2026年2月30日");
  await expect(panel.getByRole("button",{name:"Accept",exact:true})).toBeDisabled();
  await page.getByRole("button",{name:"中文"}).click();
  await card.getByRole("button",{name:"放大核对区域"}).click();
  await card.evaluate(el=>el.scrollIntoView({block:"center"}));
  await page.screenshot({path:info.outputPath("signing-zh.png")});
});

test("a CPU success with a memory guard never implies an independent result",async({page})=>{
  const s=state();
  const id=await uploadJob(s.keys.operator,s.files.small_amount!,{
    engines:["E09"],schema:{template:"purchase_contract"},native_text:"auto",repair:"off"
  });
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  await page.route("**/api/v1/jobs/*/trace",async route=>{
    const response=await route.fetch(),body=await response.json();
    const repair=body.nodes.find((node:{stage:string})=>node.stage==="repair");
    repair.quality_summary={...repair.quality_summary,regional_stops:[
      {page_index:0,role:"sign_date",reason:"region_memory"}
    ]};
    await route.fulfill({response,json:body});
  });
  await login(page,s.keys.reviewer);
  await page.goto(s.base+"/app/#/jobs/"+id+"/timeline");
  const alert=page.locator(".price-route.warn");
  await expect(alert).toContainText("Cross-check incomplete");
  await expect(alert).toContainText("Crop withheld");
  await page.getByRole("button",{name:"中文"}).click();
  await expect(alert).toContainText("未发送裁片");
  await expect(alert.getByRole("button",{name:"审核签署日期"})).toBeEnabled();
});
