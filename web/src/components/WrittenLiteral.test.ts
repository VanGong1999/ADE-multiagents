import {createElement} from "react";
import {renderToStaticMarkup} from "react-dom/server";
import {expect,it} from "vitest";
import {WrittenLiteral,writtenResult} from "./WrittenLiteral";
import {inboxReason} from "../i18n/reviewReason";

function render(raw: string, variant=true) {
  return renderToStaticMarkup(createElement(WrittenLiteral,{raw,variant}));
}
it.each(["萬","百","五","圓","〇"])("preserves the original glyph %s",glyph=>{
  expect(render("贰"+glyph+"元")).toBe('贰<mark class="written-variant">'+glyph+'</mark>元');
});
it("does not change a canonical segment or an unflagged reading",()=>{
  expect(render("叁仟肆佰")).toBe("叁仟肆佰");
  expect(render("壹万三仟",false)).toBe("壹万三仟");
  expect(render("<三>")).toContain("&lt;<mark");
});
it("does not hide a mismatch behind a variant notice",()=>{
  expect(writtenResult("match",true)).toBe("variant");
  expect(writtenResult("mismatch",true)).toBe("mismatch");
  expect(writtenResult("unreadable",true)).toBe("unreadable");
  expect(writtenResult("match",false)).toBe("match");
});
it("keeps the specific date warning in the format queue",()=>{
  expect(inboxReason(["FIELD_CONFLICT","DATE_SEPARATOR_MISSING"],"format")).toBe("DATE_SEPARATOR_MISSING");
});
