import {describe,expect,it} from "vitest";
import type {JobResult} from "../api/types";
import {group,propose,singleContract} from "./SplitRecords";

function sample(){
  return {document:{pages:[0,1,2].map(page_index=>({page_index,outcome:"ok"}))},
    template_route:{reason:"NO_SIGNAL",pages:[0,1,2].map(page_index=>({
      page_index,label:page_index?null:"purchase_contract",reason:page_index?"NO_SIGNAL":null,
      continuation:false,matches:page_index?{}:{purchase_contract:3}
    }))}} as unknown as JobResult;
}

describe("contract boundaries",()=>{
  it("offers a preview without changing the original suggestions",()=>{
    const doc=sample();
    expect(group(singleContract(doc)!)).toEqual([{start:0,end:3,template:"purchase_contract"}]);
    expect(group(propose(doc))).toHaveLength(3);
  });
  it("withholds grouping for competing evidence and failed pages",()=>{
    const doc=sample();
    doc.template_route!.pages[2]!.matches={vat_invoice:1};
    expect(singleContract(doc)).toBeNull();
    const failed=sample();
    failed.document.pages[1]!.outcome="failed";
    expect(singleContract(failed)).toBeNull();
  });
});

describe("review a possible cover",()=>{
  function withCover(){
    const doc=sample();
    const pages=doc.template_route!.pages;
    Object.assign(pages[0]!,{label:null,reason:"NO_SIGNAL",matches:{purchase_contract:1}});
    Object.assign(pages[1]!,{label:"purchase_contract",reason:null,matches:{purchase_contract:3}});
    for(const [i,p] of doc.document.pages.entries()){
      const lines=i===0?["合同名称：文具采购合同","合同编号：AA-025"]:i===1?["合同编号：AA-025","采购人（甲方）：甲","供应商（乙方）：乙"]:["采购人（盖章）：甲"];
      p.atoms=lines.map(text=>({kind:"line",text} as typeof p.atoms[number]));
    }
    return doc;
  }
  it("keeps ranges separate until the operator selects the preview",()=>{
    const doc=withCover();
    expect(group(singleContract(doc)!)).toEqual([{start:0,end:3,template:"purchase_contract"}]);
    expect(group(propose(doc))).toHaveLength(3);
  });
  it("requires two equal literal identifiers and no further evidence of a record",()=>{
    for(const alternate of ["合同编号：aa-025","合同编号：AA-026","合同编号",""]){
      const doc=withCover();
      doc.document.pages[1]!.atoms[0]!.text=alternate;
      expect(singleContract(doc)).toBeNull();
    }
    for(const label of ["合同编号","合同号","协议编号"]){
      const doc=withCover();
      doc.document.pages[2]!.atoms[0]!.text=label+"：AA-026";
      expect(singleContract(doc)).toBeNull();
    }
    const other=withCover();
    other.template_route!.pages[0]!.matches={vat_invoice:1};
    expect(singleContract(other)).toBeNull();
  });
});

it("preserves a manual boundary between adjacent invoices and inherits the last continuation",()=>{
  const doc=sample();
  doc.template_route!.pages.forEach((page,i)=>{
    page.label=i===2?null:"vat_invoice";
    page.continuation=i>0;
  });
  const rows=propose(doc);
  expect(group(rows)).toEqual([{start:0,end:3,template:"vat_invoice"}]);
  rows[1]!.first=true;
  expect(group(rows)).toEqual([
    {start:0,end:1,template:"vat_invoice"},
    {start:1,end:3,template:"vat_invoice"},
  ]);
});
