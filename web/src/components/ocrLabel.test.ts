import { expect, it } from "vitest";
import { ocrLabel } from "./ocrLabel";

it("keeps model versions distinct without interpreting aliases as built-in names", () => {
  expect(ocrLabel("X_glm_local_123456789abc")).toBe("glm_local · 123456789abc");
  expect(ocrLabel("X_glm_local_0123456789ab")).toBe("glm_local · 0123456789ab");
  for (const id of ["PDF_TEXT", "E04", "X_bad_id", "FIXTURE"]) expect(ocrLabel(id)).toBe(id);
});
