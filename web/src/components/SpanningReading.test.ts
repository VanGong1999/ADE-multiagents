import {expect,it} from "vitest";
import {uniqueFragment} from "./SpanningReading";

it("preserves both adjacent amounts and the original spacing of a shared reading",()=>{
  const row="37设备租赁35 304.17 39.54";
  expect(uniqueFragment(row,"304.17")).toEqual({before:"37设备租赁35 ",part:"304.17",after:" 39.54"});
  expect(uniqueFragment(row,"设备租赁")).toEqual({before:"37",part:"设备租赁",after:"35 304.17 39.54"});
});

it.each(["1304.17", "304.170", "304.17%", "−304.17", "3,304.17", "304.17 304.17",
  "304.17", "A304.17", "304.17/4","304.17-8","304.17，15","304.17５"])(
  "does not highlight a partial, ambiguous or non-spanning number in %s",text=>{
    expect(uniqueFragment(text,"304.17")).toBeNull();
  });

it("does not infer corrected punctuation, glyphs or subwords",()=>{
  expect(uniqueFragment("25 3O4.17 4","304.17")).toBeNull();
  expect(uniqueFragment("25 304,17 4","304.17")).toBeNull();
  expect(uniqueFragment("设备租赁总计","设备租赁")).toBeNull();
  expect(uniqueFragment("预付 x 1","1")).toBeNull();
});
