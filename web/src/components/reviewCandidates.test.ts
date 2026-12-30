import {expect,it} from "vitest";
import {candidateLinks, invoiceNotice, validReviewDate} from "./reviewCandidates";

it("checks leap years and preserves partial month precision",()=>{
  for(const s of ["2000-02-29","2024-02-29","2026-01","0001-12-31"]) expect(validReviewDate(s)).toBe(true);
  for(const s of ["1900-02-29","2026-04-31","0000-02","2026-00","2026-12-00","2026-02-03T12:01","20260501","2026-02-03 "]) expect(validReviewDate(s)).toBe(false);
});

it("uses observed atom IDs without conflating different sources or duplicate readings",()=>{
  const item={atom_id:"a",source_field:{raw:"x",normalized:null,unit:null}};
  const hits=["b","a"].map((atom_id,page_index)=>({atom_id,page_index,text:"x",kind:"line",polygon:null}));
  const alternatives=["a","b","b","unseen"].map(atom_id=>({atom_id,raw:"x",value:null}));
  const links=candidateLinks(item,{hits,alternatives});
  expect(links.map(c=>[c.primary,c.index,c.page])).toEqual([[true,1,1],[false,0,0]]);
  expect(candidateLinks(item,{hits:[],alternatives})).toEqual([]);
});

it("ties a party label to its literal reading, observed line and source page",()=>{
  const item={atom_id:"a",source_field:{raw:"0001",normalized:"0001",unit:null}};
  const hit={atom_id:"a",page_index:0,text:"甲方合同编号：0001",kind:"line",polygon:null,
    contract_number:{party:"party_a" as const,label:"甲方合同编号",raw:"0001",page_index:0}};
  const links=candidateLinks(item,{hits:[hit],alternatives:[{atom_id:"a",raw:"0002",value:"0002"}]});
  expect(links.map(c=>c.party)).toEqual(["party_a",undefined]);
  for(const change of [{page_index:1},{text:"合同编号：0001"}]){
    expect(candidateLinks(item,{hits:[{...hit,...change}]})[0]?.party).toBeUndefined();
  }
});

it("distinguishes referenced invoices from ordinary alternatives and unclassified historic ones",()=>{
  const codes=["INVOICE_REFERENCE"];
  expect(invoiceNotice(codes,{invoice_reference:true})).toBe("review.invoiceReference");
  expect(invoiceNotice(codes,{invoice_reference:false})).toBeNull();
  expect(invoiceNotice(codes,{})).toBe("review.invoiceUnknown");
  expect(invoiceNotice([],{})).toBeNull();
});
