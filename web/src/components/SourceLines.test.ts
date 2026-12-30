import {expect,it} from "vitest";
import {excerpt,differingPart} from "./SourceLines";

it("uses code point offsets for the second occurrence, including supplementary characters", () => {
  expect(excerpt("𠀀明 甲方：𠀀明",[11,19],[17,19],"𠀀明")).toEqual({left:"𠀀明 甲方：",right:""});
});

it("suppresses unverifiable source lines instead of matching a similar string", () => {
  expect(excerpt("甲方张明",[12,16],[12,14],"张明")).toBeNull();
  expect(excerpt("甲方张明",[12,17],[14,16],"张明")).toBeNull();
  expect(excerpt("甲方张明",[12,16],[14,17],"张明")).toBeNull();
});

it("compares labeled identifiers without substituting or shifting any source characters",()=>{
  const values=["GH-2026-008","GH-2026-018","GH-2026-08"];
  const parts=differingPart(values)!;
  expect(parts.map(v=>v.change)).toEqual(["0","1",""]);
  expect(parts.map(v=>v.before+v.change+v.after)).toEqual(values);
  expect(differingPart(["123","123"])).toBeNull();
  expect(differingPart(["123",""])).toBeNull();
  expect(differingPart(["𠀀29","𠀀39"])![0]?.before).toBe("𠀀");
});
