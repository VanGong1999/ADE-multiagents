import { expect, test } from "@playwright/test";
import { api, login, state } from "./helpers";

test("mixed scan preset preserves a per-file template and sends only on submit", async ({page})=>{
  const s=state();
  await login(page,s.keys.operator);
  await page.locator("nav a",{hasText:"Import"}).click();
  const requests:string[]=[];
  page.on("request",req=>{
    if(new URL(req.url()).pathname==="/api/v1/jobs" && req.method()==="POST")
      requests.push(req.headers()["idempotency-key"]??"");
  });
  await page.locator("#up-file").setInputFiles([s.files.small_amount!,s.files.invoice]);
  const invoice=page.getByRole("combobox",{name:"Extraction template for invoice.pdf"});
  await invoice.selectOption("vat_invoice");
  await page.locator("#scan-preset").click();
  await expect(page.locator("#up-schema")).toHaveValue("auto");
  await expect(invoice).toHaveValue("vat_invoice");
  await expect(page.locator("#up-orientation")).toBeChecked();
  await expect(page.locator("#up-deskew")).toBeChecked();
  await expect(page.locator("#up-recovery")).not.toBeChecked();
  expect(requests).toHaveLength(0);
  await page.locator(".upload-submit button").click();
  await expect(page.locator(".upload-queue tbody tr code.mono")).toHaveCount(2);
  expect(requests).toHaveLength(2);
  expect(new Set(requests).size).toBe(2);
  await expect(page.locator('.upload-queue .status[data-value="succeeded"]')).toHaveCount(2,{timeout:90000});
  const ids=await page.locator(".upload-queue tbody tr code.mono").allTextContents();
  for (const [index,id] of ids.entries()) {
    const result=await api<{document:{pages: {orientation?:unknown;deskew?:unknown}[]};
      template_route?:{label:string};fields:{name:string}[]}>
      (s.keys.operator,"GET","/api/v1/jobs/"+id+"/result");
    expect(result.document.pages[0]?.orientation).toBeTruthy();
    expect(result.document.pages[0]?.deskew).toBeTruthy();
    if(index===0) expect(result.template_route?.label).toBe("purchase_contract");
    else {
      expect(result.template_route).toBeFalsy();
      expect(result.fields.some(f=>f.name==="invoice_no")).toBe(true);
    }
  }
});
