import { expect,it } from "vitest";
import {capitalMarks} from "./GrossReadings";

it.each([
  ["肆万贰仟元整","肆 万 贰 仟 元 整",""],
  ["贰万零叁元整","贰万零参元整","叁"],
  ["叁万 肆仟\n捌佰元整","叁万肄什捌佰元整","肆仟"],
  ["伍万零玖拾元正","伍万玖拾元正","零"],
  ["伍万玖拾元整","伍万零玖拾元整",""],
  ["零肆分","肆分","零"],
  ["贰佰元整","贰贰佰元整",""],
  ["玖万玖仟玖佰元整","玖万玖佰元整","仟玖"],
  ["陆佰参拾元整","陆拾元整","佰参"],
  ["玖万陆仟元整","捌万陆仟元整","玖"],
])("preserves original positions of %s versus %s", (a,b,want)=>{
  const marks=capitalMarks(a,[b,a,b]);
  expect(marks.map(m=>m.ch).join("")).toBe(a);
  expect(marks.filter(m=>m.different).map(m=>m.ch).join("")).toBe(want);
});
