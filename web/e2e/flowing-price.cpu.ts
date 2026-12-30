import {execFileSync} from "node:child_process";
import {expect,test} from "@playwright/test";
import {login,state,uploadJob,waitJob} from "./helpers";

for (const mismatch of [false,true]) {
test(mismatch?"flag a mismatched amount and prevent acceptance":"follow the continuation of a written total from the original through review",async({page},info)=>{
  const s=state(),file=info.outputPath("two-lines.pdf");
  execFileSync("../.venv/bin/python",["-c",`
from reportlab.pdfgen.canvas import Canvas
from omniocr.data_factory.synth import draw_text
from sys import argv
pdf=Canvas(argv[1],pagesize=(585,550),invariant=1)
pdf.setFillColorRGB(.02,.2,.23)
draw_text(pdf,45,482,"金额核对  /  跨行原文",20)
pdf.line(45,462,540,462)
draw_text(pdf,45,396,"2.1 本合同价格为人民币（大写）壹万贰仟叁佰肆拾伍",15)
draw_text(pdf,45,370,"元陆角柒分（￥${mismatch?"12,355":"12,345"}.67元）（含税）",15)
draw_text(pdf,45,49,"样张  /  查看金额原文时请核对上下两行",11)
pdf.showPage()
pdf.save()
`,file]);
  const id=await uploadJob(s.keys.operator,file,{
    schema:{template:"purchase_contract"},native_text:"auto",engines:["E09"],languages:"chi_sim",repair:"off"
  });
  expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
  await login(page,s.keys.reviewer);
  await page.goto(s.base+"/app/#/jobs/"+id);
  await page.locator(".field-name .mono").filter({hasText:/^amount$/}).click();
  const card=page.locator(".field-amount");
  await expect(card.locator(".capital-tail")).toContainText("元陆角柒分");
  await card.locator(".capital-tail").click();
  await expect(card.locator(".paired-line mark")).toHaveText("元陆角柒分");
  await page.getByRole("button",{name:/Open field review.*amount/}).click();
  const panel=page.locator(".review-panel");
  const evidence=page.waitForResponse(r=>r.url().endsWith("/evidence/query"));
  await panel.getByRole("button",{name:"Load evidence"}).click();
  const receipt=(await (await evidence).json()).cny_check;
  expect(receipt.status).toBe(mismatch?"mismatch":"match");
  expect(receipt.computed).toBe("12345.67");
  expect(receipt.continuation.atom).not.toBe(receipt.words_atom);
  await page.getByRole("button",{name:"中文"}).click();
  await panel.locator(".capital-tail").click();
  await expect(panel.locator(".capital-tail")).toHaveAttribute("aria-pressed","true");
  await panel.locator(".capital-tail").evaluate(el=>el.scrollIntoView({block:"center"}));
  if(mismatch){
    await expect(panel.getByRole("button",{name:"接受",exact:true})).toBeDisabled();
    await expect(panel.locator(".paired-line mark")).toHaveText("元陆角柒分");
    await panel.getByRole("button",{name:/12,355/}).first().click();
    await expect(panel.locator(".paired-line mark")).toHaveText("￥12,355.67元");
  }
  await page.screenshot({path:info.outputPath(mismatch?"price-mismatch-zh.png":"two-lines-zh.png")});
});
}
