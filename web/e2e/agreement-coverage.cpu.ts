import {execFileSync} from "node:child_process";
import {expect,test,type Page,type TestInfo} from "@playwright/test";
import {login,state,uploadJob,waitJob} from "./helpers";

async function agreement(page:Page,info:TestInfo,clause:string){
  const s=state(),file=info.outputPath("scope.pdf");
  execFileSync("../.venv/bin/python",["-c",`
from reportlab.pdfgen.canvas import Canvas
from omniocr.data_factory.synth import draw_text
import sys
doc=Canvas(sys.argv[1],pagesize=(570,440),invariant=1)
for i,lines in enumerate([
 ["服务协议","协议编号：SQ-2042-012","签署日期：2042年3月2日",sys.argv[2]],
 ["双方签署","甲方代表（签字）：","乙方代表（签字）：","签字人：待确认"]
]):
 doc.setFillColorRGB(.03,.21,.22)
 for j,line in enumerate(lines):
  draw_text(doc,45,390-j*82,line,19 if not j else 16)
 doc.line(45,376,525,376)
 if i:
  doc.setStrokeColorRGB(.70,.13,.07)
  doc.circle(300,317,34)
  doc.circle(300,317,31)
  doc.setFillColorRGB(.70,.13,.07)
  draw_text(doc,281,314,"样章",16)
 draw_text(doc,45,38,"演示材料   /   原图与文字核对",11)
 doc.showPage()
doc.save()
`,file,clause]);
  const id=await uploadJob(s.keys.operator,file,{
    schema:{template:"purchase_contract"},native_text:"auto",engines:["E09"],languages:"chi_sim",repair:"off",
  });
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  await login(page,s.keys.reviewer);
  await page.goto(s.base+"/app/#/jobs/"+id+"/timeline");
  await expect(page.getByRole("region",{name:"Signatory needs review"})).toBeVisible();
  await page.getByRole("button",{name:"中文"}).click();
  return page.locator(".review-panel");
}

test("missing signatory opens the area around the original label without changing its evidence",async({page},info)=>{
  const panel=await agreement(page,info,"第七条  信息使用范围以附件为准。");
  await page.getByRole("button",{name:/审核签署人/}).click();
  await expect(panel.locator(".source-scan")).toContainText("签字栏 · 1 页");
  const reads:string[]=[];
  page.on("request",r=>{if(r.url().endsWith("/evidence/query"))reads.push(r.postDataJSON().query.atoms[0]);});
  await panel.locator('[data-hint="slot"]').first().click();
  const lens=page.locator(".evidence-lens");
  const toggle=lens.getByRole("button",{name:"查看周边"});
  await expect(toggle).toHaveAttribute("aria-pressed","true");
  await expect(lens.locator("code")).toContainText("甲方代表");
  await expect(lens.locator("code")).not.toContainText("样章");
  const pixels=()=>lens.locator("canvas").evaluate((el:HTMLCanvasElement)=>{
    const data=el.getContext("2d")!.getImageData(0,0,el.width,el.height).data;
    let red=0;
    for(let i=0;i<data.length;i+=4)if(data[i]!>140 && data[i+1]!<85 && data[i+2]!<85)red++;
    return red;
  });
  await expect.poll(pixels).toBeGreaterThan(10);
  await panel.locator(".source-scan").evaluate(el=>el.scrollIntoView({block:"start"}));
  await page.screenshot({path:info.outputPath("sign-area.png")});
  await toggle.click();
  await expect.poll(pixels).toBe(0);
  await expect(panel.locator('[id^="rv-value-"]')).toHaveValue("");
  expect(reads).toHaveLength(1);
  await page.getByRole("button",{name:"返回 ADE 流程"}).click();
  await page.getByRole("button",{name:/复核总价/}).click();
  await expect(panel.locator(".source-scan")).toContainText("可定位文字 · 2 / 2 页");
  await expect(panel.locator(".source-scan")).toContainText("未检出人民币金额");
  await expect(panel.locator(".page-clues")).toHaveCount(0);
});

test("currency-only clues preserve the full clause and cannot fill the total",async({page},info)=>{
  const panel=await agreement(page,info,"第七条  延期交付按日支付 320 元。");
  await page.getByRole("button",{name:/复核总价/}).click();
  await expect(panel.locator(".source-scan")).toContainText("人民币金额线索 · 1 页");
  const clue=panel.getByRole("button",{name:/金额待核实/});
  await clue.click();
  await expect(clue).toHaveAttribute("aria-pressed","true");
  await expect(panel.locator(".hits li[data-current=true]")).toContainText("延期交付");
  await expect(page.locator(".evidence-lens code")).toContainText("320");
  await expect(panel.locator('[id^="rv-value-"]')).toHaveValue("");
  await panel.locator(".source-scan").evaluate(el=>el.scrollIntoView({block:"start"}));
  await page.screenshot({path:info.outputPath("currency.png")});
  await page.getByRole("button",{name:"English"}).click();
  await expect(panel.locator(".source-scan")).toContainText("CNY clues · 1");
});
