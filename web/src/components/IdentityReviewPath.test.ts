import {expect,it} from "vitest";
import type {Field} from "../api/types";
import {identityIssue} from "./IdentityReviewPath";
import {inboxReason} from "../i18n/reviewReason";

const base = {
  path:"sign_date",disposition:"needs_review",normalized:null,evidence:[{atom_id:"a"}],
  reasons:["DATE_UNPARSEABLE","DATE_ISOLATED_HEADING","FIELD_CONFLICT"]
} as Field;
it("prioritizes the standalone label when no date is usable",()=>{
  expect(identityIssue(base)).toBe("DATE_ISOLATED_HEADING");
  expect(inboxReason(["CRITICAL_FIELD_REQUIRES_REVIEW","DATE_ISOLATED_HEADING"],"sign_date")).toBe("DATE_ISOLATED_HEADING");
  expect(inboxReason(base.reasons,"field_conflict")).toBe("FIELD_CONFLICT");
});
it("handles contract IDs separately",()=>{
  expect(identityIssue({...base,path:"contract_no",reasons:["IDENTIFIER_FORMAT"]})).toBe("IDENTIFIER_FORMAT");
});
it.each([
  {path:"records[1].sign_date"}, {path:"contract_no"}, {review:{decision:"reject"}},
  {evidence:[]}, {normalized:"2030-04-06"}, {disposition:"missing"},
  {reasons:["DATE_INVALID","REDACTED_BY_ACL"]}, {reasons:["FIELD_CONFLICT"]}
])("omits unavailable or unrelated rows %o",patch=>{
  expect(identityIssue({...base,...patch} as Field)).toBeNull();
});
