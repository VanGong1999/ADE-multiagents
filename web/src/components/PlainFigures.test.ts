import {createElement} from "react";
import {renderToStaticMarkup} from "react-dom/server";
import {it,expect} from "vitest";
import type {EvidenceReceipt} from "../api/types";
import {PrintedFigures,verifiedSelection} from "./AmountPair";

function proof(){
  const pair={atoms:["head","tail"],head:"￥35",tail:"806.30",engines:["E09","E10"],
    verification:"cross_checked",words:"叁万伍仟捌佰零陆元叁角整",value:"35806.30"};
  const row={digits:"35\n806.30",symbol:"￥",words:pair.words,marker_unclear:false,ambiguous:false,
    words_unreadable:false,words_conflict:false};
  const band={...row,engine:"E10",digit_layout:"wrapped",status:"match",computed:pair.value,
    comparison_rows:{status:"same_digits",atom_id:"tail",readings:[
      {...row,engine:"E09"},{...row,engine:"E10"},{...row,engine:"E10",regional:true}
    ]}};
  const base={page_index:2,polygon:[[3,4],[4,4],[4,5],[3,5]]};
  return {amount_pair:pair,revision:4,coverage:{complete:true},hits:[
    {...base,atom_id:"head",text:pair.words+"（￥35",price_band:band,
      split_check:{head:pair.head,tail:pair.tail,status:"match",words:pair.words,computed:pair.value,selectable:true,next_atom:"tail"}},
    {...base,atom_id:"tail",text:"806.30）（含税）"}
  ]} as unknown as EvidenceReceipt;
}

it.each(["ok","different_page_read","lost_prefix","same_engine","regional_only","missing","duplicate","moved_break","unclear_section","other_atom","digits","native","valid_pdf"])("checks both readings and the bound crop %s",change=>{
  const item=proof();
  const pair=item.amount_pair!,top=item.hits[0]!,band=top.price_band!,matrix=band.comparison_rows!;
  if(change==="different_page_read")matrix.readings[1]!.digits="35\n806.31";
  if(change==="lost_prefix")matrix.readings[0]!.prefix_missing=true;
  if(change==="same_engine")matrix.readings[0]!.engine="E10";
  if(change==="regional_only")matrix.readings.splice(0,2);
  if(change==="missing")delete top.price_band;
  if(change==="duplicate")matrix.readings.push(matrix.readings[0]!);
  if(change==="moved_break")matrix.readings[1]!.digits="358\n06.30";
  if(change==="unclear_section")matrix.readings[0]!.section_unclear=true;
  if(change==="other_atom")matrix.atom_id="not-on-receipt";
  if(change==="digits" && band.status==="match")band.digits="35\n80630";
  if(change==="native" || change==="valid_pdf"){
    pair.verification="native";
    delete top.price_band;
    if(change==="valid_pdf")pair.engines=["PDF_TEXT"];
  }
  expect(verifiedSelection(item,["head","tail"],4)).toEqual(["ok","valid_pdf"].includes(change)?pair:null);
});

it.each(["22\n000","1,8\n05.01","39\n600．75"])("retains the physical break in %s",digits=>{
  const markup=renderToStaticMarkup(createElement(PrintedFigures,{digits}));
  expect(markup).toContain("↵");
  for(const fragment of digits.split("\n"))expect(markup).toContain(">"+fragment+"<");
});
it("does not split a contiguous decimal",()=>{
  expect(renderToStaticMarkup(createElement(PrintedFigures,{digits:"285.50"}))).toBe("<bdi>285.50</bdi>");
});
