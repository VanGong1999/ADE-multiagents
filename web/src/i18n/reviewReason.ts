import { hasKey } from "./index";
import type { MessageKey } from "./messages";

export function reviewReason(code: string, t: (key: MessageKey) => string): string {
  const exact = `reviewReason.${code}`;
  if (hasKey(exact)) return t(exact);
  const [name, ...args] = code.split(":");
  const key = `reviewReason.${name}`;
  if (!hasKey(key)) return code;
  return [t(key), ...args].join(" · ");
}

export function reviewTarget(target: string, t: (key: MessageKey, vars: {n:number}) => string): string {
  const quantity=/^field:line_items\[(\d{1,8})\]\.quantity$/.exec(target);
  if(quantity) return t("review.itemQuantity",{n:Number(quantity[1])+1});
  return /^page:\d+$/.test(target)
    ? t("workbench.page", {n: Number(target.slice(5)) + 1})
    : target.replace(/^field:/, "");
}

const formatIssues = new Set([
  "CNY_CURRENCY_WRAP",
  "CNY_WORDS_ONLY",
  "CNY_WORDS_WRAPPED",
  "CNY_AGREEMENT_SCOPE",
  "AMOUNT_FRAGMENTED_DIGITS",
  "AMOUNT_CLAUSE_CONTINUES",
  "AMOUNT_FORM_REVIEW",
  "ALTERNATIVE_FORMAT",
  "AMBIGUOUS_NUMBER",
  "BOOLEAN_UNPARSEABLE",
  "CONSTRAINT_ENUM",
  "CONSTRAINT_LENGTH",
  "CONSTRAINT_MULTIPLE",
  "CONSTRAINT_PATTERN",
  "CONSTRAINT_RANGE",
  "CURRENCY_MARK_UNSUPPORTED",
  "CURRENCY_UNIT_MISMATCH",
  "DATE_INVALID",
  "DATE_PRECISION_MONTH",
  "DATE_SEPARATOR_VARIANT",
  "DATE_SEPARATOR_MISSING", "DATE_MIXED_SEPARATORS","DATE_STENCIL_REVIEW",
  "DATE_ISOLATED_HEADING", "DATE_UNPARSEABLE",
  "DIGITS_EXPECTED",
  "IDENTIFIER_FORMAT",
  "INTEGER_EXPECTED",
  "NUMBER_UNPARSEABLE",
  "QUALIFIED_NUMBER"
]);

export function inboxReason(codes: string[], focus: string): string {
  if (codes.includes("INVOICE_QUANTITY_OVERLAP")) return "INVOICE_QUANTITY_OVERLAP";
  if (codes.includes("OCR_OVERLAPPING_NUMBER")) return "OCR_OVERLAPPING_NUMBER";
  if (focus === "ocr_numbers" && codes.includes("OCR_NUMBER_CONFLICT")) return "OCR_NUMBER_CONFLICT";
  if (codes.includes("OCR_OVERLAPPING_ROW")) return "OCR_OVERLAPPING_ROW";
  if (codes.includes("OCR_NUMBER_CONFLICT")) return "OCR_NUMBER_CONFLICT";
  if (codes.includes("INVOICE_REFERENCE")) return "INVOICE_REFERENCE";
  if (focus === "field_conflict" && codes.includes("FIELD_CONFLICT")) return "FIELD_CONFLICT";
  return codes.find(code => formatIssues.has(code))
    ?? codes.find(code => code !== "CRITICAL_FIELD_REQUIRES_REVIEW")
    ?? codes[0] ?? "—";
}
