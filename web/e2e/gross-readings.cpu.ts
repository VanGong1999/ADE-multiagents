import {execFileSync} from "node:child_process";
import {expect,test} from "@playwright/test";
import {login,state,uploadJob,waitJob} from "./helpers";

for (const comparison of [false,true]) {
  test(comparison?"inspect simulated conflicting OCR readings without writing a value":"start a draft where the first group spans two lines",async({page},info)=>{
    const s=state(),file=info.outputPath("gross.pdf");
    execFileSync("../.venv/bin/python",["-c",`
from reportlab.pdfgen.canvas import Canvas
from omniocr.data_factory.synth import draw_text
from sys import argv
pdf=Canvas(argv[1],pagesize=(600,440),invariant=1)
pdf.setFillColorRGB(.03,.21,.22)
draw_text(pdf,40,390,"采购合同  /  结算条款",20)
pdf.line(40,374,545,374)
draw_text(pdf,40,340,"合同编号：DEMO-089",14)
draw_text(pdf,40,270,"2.8 本合同价格为人民币（大写）壹拾贰万叁仟肆佰伍拾陆元整（￥12",15)
draw_text(pdf,40,243,"3,456.00）（含税）。",15)
draw_text(pdf,40,40,"演示样张  /  复核数字与分隔符",11)
pdf.showPage()
pdf.save()
`,file]);
    const id=await uploadJob(s.keys.operator,file,{
      schema:{template:"purchase_contract"},native_text:"auto",engines:["E09"],languages:"chi_sim",repair:"off"
    });
    expect(await waitJob(s.keys.operator,id)).toBe("succeeded");
    if(comparison)await page.route("**/evidence/query",async route=>{
      const response=await route.fetch(),body=await response.json();
      const header=body.hits.find((row:{text:string})=>row.text.includes("本合同价格"));
      const end=body.hits.find((row:{text:string})=>row.text.includes("含税"));
      const top=Math.floor(header.polygon[0][1])-20;
      delete header.split_check;
      const row={words:"壹拾贰万叁仟肆佰伍拾陆元整",marker_unclear:false,ambiguous:false,words_unreadable:false,words_conflict:false};
      header.price_band={status:"region_only",engine:"E10",region:[[65,top],[1580,top],[1580,top+168],[65,top+168]],
        comparison_rows:{atom_id:end.atom_id,status:"different",crop_line:2,readings:[
          {...row,engine:"E09",digits:"12\n3,458.00",symbol:"Y",marker_unclear:true},
          {...row,engine:"E10",digits:"12\n3,456.00",symbol:"￥"},
          {...row,engine:"E10",regional:true,digits:"12\n3.456.00",symbol:"￥",ambiguous:true}
        ]}};
      await route.fulfill({response,json:body});
    });
    await login(page,s.keys.reviewer);
    await page.goto(s.base+"/app/#/jobs/"+id+"/reviews");
    await page.getByRole("button",{name:"amount",exact:true}).click();
    const panel=page.locator(".review-panel");
    await panel.locator(".page-clues button").first().click();
    const draft=panel.getByLabel("Corrected value");
    await expect(draft).toHaveValue("");
    if(comparison){
      const group=panel.locator(".gross-readings");
      await expect(group).toContainText("Digits differ");
      await expect(group.locator("em[data-kind=different]")).toHaveText(["8","6","6"]);
      await group.getByRole("button",{name:/Tesseract/}).click();
      await expect(panel.locator("li").filter({hasText:"3,456.00"}).last().locator("button.link").first()).toHaveAttribute("aria-pressed","true");
      await group.getByRole("button").last().click();
      await expect(draft).toHaveValue("");
      await page.getByRole("button",{name:"中文"}).click();
      await expect(group).toContainText("小数点重复");
      await group.evaluate(el=>el.scrollIntoView({block:"center"}));
      await page.screenshot({path:info.outputPath("readings-zh.png")});
    }else{
      await panel.getByRole("button",{name:"Select both lines and fill draft"}).click();
      await expect(draft).toHaveValue("123456.00");
      await expect(draft).toHaveAttribute("readonly","");
      await page.getByRole("button",{name:"中文"}).click();
      await panel.locator(".joint-amount").evaluate(el=>el.scrollIntoView({block:"center"}));
      await page.screenshot({path:info.outputPath("draft-zh.png")});
    }
  });
}
