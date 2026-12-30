import {expect,it} from "vitest";
import {format} from "./index";
import {inboxReason,reviewReason} from "./reviewReason";

it("shows actionable contract problems before the generic critical-field notice",()=>{
  const codes=["CRITICAL_FIELD_REQUIRES_REVIEW","FIELD_CONFLICT","IDENTIFIER_FORMAT"];
  expect(inboxReason(codes,"field_conflict")).toBe("FIELD_CONFLICT");
  const code=inboxReason(codes,"format_issue");
  expect(reviewReason(code,k=>format("zh-CN",k))).toContain("前缀");
  expect(reviewReason(code,k=>format("en",k))).toContain("identifier");
  expect(inboxReason([],"")).toBe("—");
});

it("explains ambiguous numeric readings without suggesting joined digits", () => {
  const code = inboxReason(["CRITICAL_FIELD_REQUIRES_REVIEW", "AMBIGUOUS_NUMBER"], "format_issue");
  expect(code).toBe("AMBIGUOUS_NUMBER");
  expect(reviewReason(code, k => format("zh-CN", k))).toContain("跨栏");
  expect(reviewReason(code, k => format("en", k))).toContain("columns");
});

it("prioritizes the overlapping digit alert in the batch inbox",()=>{
  const codes=["OCR_SOURCE_CONFLICT","OCR_REVIEW_GROUP:1/2","OCR_OVERLAPPING_NUMBER"];
  expect(reviewReason(inboxReason(codes,""),k=>format("zh-CN",k))).toContain("数字分歧");
  expect(reviewReason(inboxReason(codes,""),k=>format("en",k))).toContain("digits");
  expect(inboxReason(["OCR_SOURCE_CONFLICT","OCR_OVERLAPPING_ROW"],"")).toBe("OCR_OVERLAPPING_ROW");
});
