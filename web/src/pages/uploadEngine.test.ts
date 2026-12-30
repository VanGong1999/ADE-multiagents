import {describe,expect,it} from "vitest";
import type {Engine} from "../api/types";
import {filePlan,localChoices} from "./uploadEngine";

const base:Engine = {id:"E04", name:"PP-OCRv5", kind:"local_cli", status:"observed_local",
  default:true, enabled_in_profile:true, dispatchable:true, provider_loaded:true};
const engines:Engine[] = [
  {...base,id:"E01",name:"MinerU",default:false,input_scope:"local_raster"},
  base,
  {...base,id:"E09",name:"Tesseract",default:false,scan_options:true},
];
const batch = {engine:"E09",mode:"balanced",language:"chi_sim",resolution:"auto",pairDpi:"300",
  template:"auto",textLayer:"verify" as const,deskew:true,recovery:true,orientation:true};
const row = {pdf:true,languageChoice:null,schemaChoice:null};

describe("per-file local engines",()=>{
  it("uses row-specific OCR options without leaking Tesseract settings",()=>{
    const ocr=filePlan(engines,batch,{...row,engineChoice:"E01"});
    expect(ocr.options).toEqual({mode:"balanced",languages:"auto",engines:["E01"],native_text:"off",dpi:200});
    expect(ocr.submittedEngine).toBe("MinerU");
    const mobile=filePlan(engines,batch,{...row,engineChoice:"E04"});
    expect(mobile.options).toEqual({mode:"balanced",languages:"auto",engines:["E04"],native_text:"verify"});
    const inherited=filePlan(engines,batch,row);
    expect(inherited.options).toMatchObject({engines:["E09"],dpi:250,deskew:true,auto_orient:true,scan_recovery:true});
    expect(inherited.options.languages).toBe("chi_sim");
  });
  it("only sends scan policies to advertised local engines, including per-file overrides",()=>{
    const available=engines.map(e=>({...e,scan_options:true}));
    for(const engineChoice of ["E01","E04","E09"]){
      const plan=filePlan(available,{...batch,engine:"multi"},{...row,engineChoice});
      expect(plan.options).toMatchObject({engines:[engineChoice],deskew:true,auto_orient:true,scan_recovery:true});
    }
    expect(filePlan(available,{...batch,engine:"multi"},row).scanOptions).toBe(false);
    expect(filePlan(available,{...batch,engine:"pair"},row).options).not.toHaveProperty("deskew");
    expect(filePlan(available.map(e=>({...e,kind:"http_external"})),{...batch,engine:"E01"},row).scanOptions).toBe(false);
  });
  it("restores file language and PDF layer on switching away from MinerU",()=>{
    const plan=filePlan(engines,{...batch,engine:"E01"},{...row,engineChoice:"E09",languageChoice:"eng",textLayer:"auto"});
    expect(plan.mobile).toBe(false);
    expect(plan.submittedLayer).toBe("auto");
    expect(plan.submittedLanguage).toBe("eng");
    expect(plan.submittedDpi).toBe("200");
    const png=filePlan(engines,batch,{...row,pdf:false,engineChoice:"E01"});
    expect(png.options).not.toHaveProperty("native_text");
    expect(png.options).not.toHaveProperty("dpi");
  });
  it("only enables adaptive region reading on supported engines",()=>{
    const adaptive={...batch,resolution:"adaptive"};
    expect(filePlan(engines,adaptive,row).options.high_res_roi).toBe(true);
    const basic=filePlan(engines,adaptive,{...row,engineChoice:"E01"});
    expect(basic.submittedDpi).toBe("200");
    expect(basic.options).not.toHaveProperty("high_res_roi");
  });
  it("applies explicit resolution only to single local PDFs and restores inherited DPI",()=>{
    const override={...row,dpiChoice:"200"};
    expect(filePlan(engines,batch,override).options.dpi).toBe(200);
    expect(filePlan(engines,batch,row).options.dpi).toBe(250);
    expect(filePlan(engines,batch,{...override,pdf:false}).options).not.toHaveProperty("dpi");
    const adaptive={...batch,resolution:"adaptive"};
    expect(filePlan(engines,adaptive,override).options).not.toHaveProperty("high_res_roi");
    expect(filePlan(engines,{...batch,engine:"pair"},override).options.dpi).toBe(300);
    expect(filePlan(engines,{...batch,engine:"multi"},override).localPdf).toBe(false);
  });
  it("keeps local MinerU opt-in and preserves audit selection",()=>{
    for(const engine of ["multi","dynamic"]){
      const group={...batch,engine};
      expect(filePlan(engines,group,row).options.engines).toEqual(["E04","E09"]);
      expect(filePlan(engines,group,{...row,engineChoice:"E01"}).options.engines).toEqual(["E01"]);
    }
    expect(filePlan(engines,{...batch,engine:"multi"},row).options.mode).toBe("audit");
  });
  it("rejects stale overrides and excludes providers restricted to pinned inputs",()=>{
    const restricted:Engine[]=[{...base,provider_loaded:false},
      {...base,id:"E01",kind:"http_external"},{...base,id:"E02",input_scope:"pinned_pdf_pages"}];
    expect(localChoices(restricted)).toEqual([]);
    expect(filePlan(restricted,batch,{...row,engineChoice:"E04"}).invalid).toBe(true);
  });
});

describe("dual audit and trusted text",()=>{
  const audit={...batch,engine:"multi",textLayer:undefined};
  it("requests raster readings alongside the trusted layer for dual audit PDFs",()=>{
    const plan=filePlan(engines,audit,row);
    expect(plan.options).toMatchObject({mode:"audit",engines:["E04","E09"],native_text:"verify"});
    expect(plan.submittedLayer).toBe("verify");
    expect(plan.maySkipAudit).toBe(false);
    expect(filePlan(engines,audit,{...row,pdf:false}).options).not.toHaveProperty("native_text");
  });
  it("preserves explicit policies and flags only audits which may skip OCR",()=>{
    for(const layer of ["off","auto","profile","verify"] as const){
      const plan=filePlan(engines,{...audit,textLayer:layer},row);
      expect(plan.submittedLayer).toBe(layer);
      expect(plan.maySkipAudit).toBe(["profile","auto"].includes(layer));
      expect(filePlan(engines,audit,{...row,textLayer:layer}).options).toEqual(plan.options);
    }
    expect(filePlan(engines,audit,{...row,engineChoice:"E04"}).submittedLayer).toBe("profile");
    expect(filePlan(engines,audit,{...row,engineChoice:"E01"}).submittedLayer).toBe("off");
    expect(filePlan(engines,{...audit,engine:"dynamic"},row).submittedLayer).toBe("profile");
  });
});

it("keeps registered services opt-in and allows a pinned pair or row override",()=>{
  const custom={...base,id:"X_demo_123456789abc",name:"My model",kind:"local_http",default:false};
  const available=[...engines,custom];
  expect(localChoices(available)).toContain(custom);
  expect(filePlan(available,{...batch,engine:"dynamic"},row).options.engines).toEqual(["E04","E09"]);
  const group={...batch,engine:"duo",duo:[custom.id,"E04"]};
  expect(filePlan(available,group,row).options).toMatchObject({engines:group.duo,mode:"audit",native_text:"off"});
  expect(filePlan(available,{...group,duo:[custom.id,custom.id]},row).invalid).toBe(true);
  expect(filePlan(available,group,{...row,engineChoice:custom.id}).options.engines).toEqual([custom.id]);
  expect(filePlan(engines,group,row).invalid).toBe(true);
});

it("skips region rereads without disabling two-engine verification or fixed DPI",()=>{
  const settings={...batch,engine:"multi",resolution:"adaptive",skipRepair:true};
  const skipped=filePlan(engines,settings,row);
  expect(skipped.submittedDpi).toBe("200");
  expect(skipped.options).toMatchObject({mode:"audit",repair:"off",native_text:"verify"});
  expect(skipped.options.engines).toHaveLength(2);
  expect(skipped.options).not.toHaveProperty("high_res_roi");
  expect(filePlan(engines,settings,{...row,engineChoice:"E09",dpiChoice:"300"}).options.dpi).toBe(300);
  const restored=filePlan(engines,{...settings,engine:"E09",skipRepair:false},row);
  expect(restored.options.high_res_roi).toBe(true);
  expect(restored.options).not.toHaveProperty("repair");
});

describe("CPU and scoped readers in the same profile",()=>{
  const mobile:Engine={...base,id:"E10",default:false,scan_options:true,page_parallelism:2};
  const tesseract:Engine={...base,id:"E09",scan_options:true,page_parallelism:2};
  const scoped:Engine={...base,id:"E02",default:false,kind:"http_external",input_scope:"pinned_pdf_pages",pinned_dpi:300};
  const available=[mobile,scoped,tesseract];

  it("leaves GLM out of local routing and binds its DPI to explicit page comparisons",()=>{
    const local=filePlan(available,{...batch,engine:"dynamic"},row);
    expect(local.options.engines).toEqual(["E09","E10"]);
    expect(local.options).not.toHaveProperty("auto_orient");
    expect(local.submittedLayer).toBe("verify");
    for(const [engine,reader] of [["multi","E09"],["mobile-glm","E10"]] as const){
      const audit=filePlan(available,{...batch,engine},row);
      expect(audit.options).toMatchObject({engines:[reader,"E02"],mode:"audit",native_text:"off",dpi:300});
      expect(audit.options).not.toHaveProperty("deskew");
    }
    expect(filePlan([mobile,tesseract],{...batch,engine:"mobile-glm"},row).invalid).toBe(true);
  });

  it("applies per-file settings and page concurrency only on eligible readers",()=>{
    const settings={...batch,engine:"mobile-glm",parallelPages:true};
    const choice={...row,engineChoice:"E10",languageChoice:"eng",dpiChoice:"250"};
    const override=filePlan(available,settings,choice);
    expect(override.options).toMatchObject({languages:"eng",native_text:"verify",dpi:250,page_parallelism:2,engines:["E10"]});
    expect(override.options).not.toHaveProperty("auto_orient");
    expect(filePlan(available,settings,row).options).not.toHaveProperty("page_parallelism");
    expect(filePlan(available,settings,{...choice,pdf:false}).options).not.toHaveProperty("page_parallelism");
  });
});
