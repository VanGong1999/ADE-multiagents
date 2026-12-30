import { defineConfig } from "@playwright/test";
import { randomUUID } from "node:crypto";

// Propagated to setup, teardown and workers so concurrent isolated runs never share credentials,
// server ownership or cleanup pointers.
process.env.OMNIOCR_E2E_RUN ??= randomUUID();

export default defineConfig({
  testDir: "./e2e",
  ...(process.env.OMNIOCR_E2E_CPU==="1" ? {testMatch:"**/*.cpu.ts"} : {}),
  timeout: 120_000,
  expect: { timeout: 20_000 },
  fullyParallel: false,
  workers: 1,
  retries: 0,
  reporter: [["list"]],
  globalSetup: "./e2e/global-setup.ts",
  globalTeardown: "./e2e/global-teardown.ts",
  use: {
    browserName: "chromium",
    ...(process.env.OMNIOCR_E2E_CHROME === "1" ? { channel: "chrome" } : {}),
    headless: true,
    viewport: { width: 1440, height: 900 },
    locale: "en-US",
    timezoneId: "UTC",
    trace: "off",
    screenshot: "off",
  },
});
