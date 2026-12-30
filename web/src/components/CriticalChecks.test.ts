import {it,expect} from "vitest";
import type {Field} from "../api/types";
import {criticalChecks} from "./CriticalChecks";
import {digitMarks} from "./GrossReadings";

const base={critical:true,evidence:[{page_index:3}],normalized:"45600.00",reasons:[],disposition:"needs_review"};
it.each([
  [{reasons:["REDACTED_BY_ACL","FIELD_CONFLICT"]},"hidden",false,false],
  [{review:{decision:"reject"}},"rejected",false,false],
  [{review:{decision:"correct"},reasons:["FIELD_CONFLICT"]},"corrected",false,true],
  [{review:{decision:"accept"}},"confirmed",false,true],
  [{reasons:["CNY_WORDS_MISMATCH"]},"conflict",true,true],
  [{reasons:["OCR_SOURCE_CONFLICT"]},"conflict",true,true],
  [{disposition:"accepted"},"accepted",false,true],
  [{evidence:[],normalized:null},"unlocated",true,false],
  [{evidence:[],derivation:{}},"derived",true,true],
  [{normalized:null},"invalid",true,false],
  [{normalized:"0"},"pending",true,true],
] as const)("distinguish critical field outcomes %s",(overrides,state,actionable,value)=>{
  const [c]=criticalChecks([{...base,...overrides} as unknown as Field,{...base,critical:false} as unknown as Field]);
  expect(c).toMatchObject({state,actionable,value});
  if(["hidden","rejected"].includes(state))expect(c?.page).toBeUndefined();
});
it("preserves conflicting marks on a wrapped line",()=>{
  expect(digitMarks("2\n3.457.00",["2\n3.456.00"]).filter(d=>d.kind!=="same").map(d=>d.ch)).toEqual(["\n",".","7","."]);
});
