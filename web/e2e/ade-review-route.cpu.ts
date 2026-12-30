import {execFileSync} from "node:child_process";
import {expect,test} from "@playwright/test";
import {login,state,uploadJob,waitJob} from "./helpers";

test("start at a specific ADE signing rerun and return without claiming or filling anything",async({page},info)=>{
  test.skip(!process.env.OMNIOCR_E2E_PPV5,"Requires local mobile models");
  const s=state(),file=info.outputPath("signing.pdf");
  execFileSync("../.venv/bin/python",["-c",`
from reportlab.pdfgen.canvas import Canvas
from omniocr.data_factory.synth import draw_text
from sys import argv
pdf=Canvas(argv[1],pagesize=(460,440),invariant=1)
for i,day in enumerate([13,17]):
    pdf.setFillColorRGB(.03,.21,.22)
    draw_text(pdf,40,390,"签约记录   /   0"+str(i+1),19)
    pdf.line(40,361,420,361)
    draw_text(pdf,40,296,"签署日期：2027年11月"+str(day)+"日",17)
    draw_text(pdf,40,40,"演示文档   /   合同签署页",11)
    pdf.showPage()
pdf.save()
`,file]);
  const job=await uploadJob(s.keys.operator,file,{
    schema:{template:"purchase_contract"},native_text:"off",engines:["E10","E09"],
    languages:"chi_sim",mode:"audit",dpi:200,high_res_roi:true,repair:"auto",
  });
  expect(await waitJob(s.keys.operator,job)).toBe("succeeded");
  await login(page,s.keys.reviewer);
  const decisions:string[]=[];
  page.on("request",req=>{
    if(req.method()==="POST" && /\/(claim|decisions)$/.test(req.url()))decisions.push(req.url());
  });
  await page.goto(s.base+"/app/#/jobs/"+job+"/timeline");
  const shortcut=page.getByRole("button",{name:"Review signing date on page 2"});
  await shortcut.click();
  const active=page.locator(".signing-checks [aria-pressed=true]");
  await expect(active).toContainText("Page 2");
  await expect(page.getByLabel("Corrected value")).toHaveValue("");
  await page.getByRole("button",{name:"中文"}).click();
  await active.evaluate(el=>el.scrollIntoView({block:"center"}));
  await page.screenshot({path:info.outputPath("date-route.png")});
  await page.getByRole("button",{name:"返回 ADE 流程"}).click();
  await expect(page.locator(".band-route [data-field=sign_date]")).toHaveCount(2);
  expect(decisions).toEqual([]);
});
