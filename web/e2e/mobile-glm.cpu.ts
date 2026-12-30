import {expect,test,type Page} from "@playwright/test";
import {login,state} from "./helpers";

async function prepare(page:Page,mixed:boolean){
  const s=state();
  await page.route("**/api/v1/engines",async route=>{
    const response=await route.fetch(),body=await response.json();
    const cpu={...body.engines.find((e:{id:string})=>e.id==="E09"),scan_options:false,page_parallelism:undefined};
    body.engines=[
      {...cpu,id:"E10",default:false,name:"PP-OCRv5 Mobile · CPU"},
      {...cpu,id:"E02",default:false,name:"GLM-OCR",kind:"http_external",input_scope:"pinned_pdf_pages",
       pinned_dpi:300,mixed_pages:mixed,price_bands:mixed,date_bands:mixed},
      cpu
    ];
    await route.fulfill({response,json:body});
  });
  await login(page,s.keys.operator);
  await page.locator("nav a",{hasText:"Import"}).click();
  await page.locator("#up-file").setInputFiles([s.files["采购合同-华东"]!,s.files["采购合同-华北"]!]);
  const bodies:string[]=[];
  await page.route(url=>url.pathname==="/api/v1/jobs",async route=>{
    if(route.request().method()!=="POST")return route.continue();
    bodies.push(route.request().postDataBuffer()!.toString());
    // Exercise stale capabilities after selection without a network model.
    await route.fulfill({status:422,json:{code:"ENGINE_NOT_IN_PROFILE"}});
  });
  await expect(page.locator("#up-engine option[value=mobile-glm]")).toHaveCount(1);
  return bodies;
}

test("explicit Mobile + GLM keeps the scope and per-file DPI on the whole batch",async({page},info)=>{
  const bodies=await prepare(page,true);
  const readers=page.locator("#up-engine");
  await expect(readers).toHaveValue("");
  await expect(readers.locator('option[value="multi"]')).toContainText(/Tesseract.*GLM-OCR/);
  await readers.selectOption("mobile-glm");
  await expect(page.locator("#up-mode")).toHaveValue("audit");
  await expect(page.locator("#up-mode")).toBeDisabled();
  await expect(page.locator("#up-dpi")).toBeDisabled();
  await expect(page.locator("#up-layer")).toHaveValue("off");
  await expect(page.locator("#up-schema")).toHaveValue("purchase_contract");
  await expect(page.locator(".queue-dpi")).toHaveText(["300 DPI","300 DPI"]);
  await expect(page.getByText("Pinned 300 DPI render.",{exact:false})).toBeVisible();
  await expect(page.locator(".mobile-ocr")).toContainText("4 MiB");
  await page.getByRole("button",{name:"中文"}).click();
  await expect(page.locator(".mobile-ocr")).toContainText("保留分辨率");
  await page.locator(".mobile-ocr").evaluate(el=>el.scrollIntoView({block:"center"}));
  await page.screenshot({path:info.outputPath("mixed.png")});
  await page.getByRole("button",{name:"English"}).click();
  await page.getByRole("button",{name:"Submit",exact:true}).click();
  await expect.poll(()=>bodies.length).toBe(2);
  for(const body of bodies){
    expect(body).toContain('"engines":["E10","E02"]');
    expect(body).toContain('"native_text":"off"');
    expect(body).toContain('"mode":"audit"');
    expect(body).toContain('"dpi":300');
    expect(body).not.toMatch(/"E09"|permit.json|glm_scope|whole_pages/);
  }
  await expect(page.getByTestId("upload-queue").getByText("ENGINE_NOT_IN_PROFILE")).toHaveCount(2);
});

test("switching to local routing removes GLM from both requests",async({page})=>{
  const bodies=await prepare(page,false);
  await page.locator("#up-layer").selectOption("verify");
  await page.locator("#up-engine").selectOption("mobile-glm");
  await expect(page.locator(".mobile-ocr")).toContainText("without coordinates");
  await page.locator("#up-engine").selectOption("dynamic");
  await expect(page.locator("#up-layer")).toHaveValue("verify");
  await expect(page.locator("#up-dpi")).toBeEnabled();
  await expect(page.locator("#up-deskew")).toHaveCount(0);
  await page.getByRole("button",{name:"Submit",exact:true}).click();
  await expect.poll(()=>bodies.length).toBe(2);
  for(const body of bodies){
    expect(body).toContain('"engines":["E09","E10"]');
    expect(body).toContain('"native_text":"verify"');
    expect(body).not.toMatch(/"E02"|"dpi":300/);
  }
});
