import { describe, expect, it } from "vitest";
import { studioEn, studioZh } from "./studioMessages";
describe("studio translations", () => {
    it("gives every schema, relation and administration control matching bilingual resources", () => {
        expect(Object.keys(studioEn).sort()).toEqual(Object.keys(studioZh).sort());
        for (const key of Object.keys(studioEn) as (keyof typeof studioEn)[]) {
            expect(studioZh[key].trim(), key).not.toBe("");
            expect([...studioZh[key].matchAll(/\{(\w+)\}/g)].map(m => m[1]), key).toEqual([...studioEn[key].matchAll(/\{(\w+)\}/g)].map(m => m[1]));
        }
    });
});
