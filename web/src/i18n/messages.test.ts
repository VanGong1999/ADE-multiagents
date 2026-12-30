import { describe, expect, it } from "vitest";

import { format } from "./index";
import { en, zh } from "./messages";

const placeholders = (s: string) => [...s.matchAll(/\{(\w+)\}/g)].map((m) => m[1]).sort();

describe("messages", () => {
  it("zh and en define exactly the same keys", () => {
    expect(Object.keys(en).sort()).toEqual(Object.keys(zh).sort());
  });

  it("every translation keeps the same placeholders and is non-empty", () => {
    for (const key of Object.keys(zh) as (keyof typeof zh)[]) {
      expect(en[key].trim(), key).not.toBe("");
      expect(placeholders(en[key]), key).toEqual(placeholders(zh[key]));
    }
  });

  it("formats variables without translating them", () => {
    expect(format("en", "workbench.page", { n: 3 })).toBe("Page 3");
    expect(format("zh-CN", "workbench.page", { n: 3 })).toBe("第 3 页");
    expect(format("en", "review.conflict", { old: 2, new: 4 })).toContain("2 → 4");
  });
});
