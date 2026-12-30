import { existsSync, readFileSync, rmSync } from "node:fs";

import { STATE_POINTER } from "./global-setup";

export default async function globalTeardown(): Promise<void> {
  if (!existsSync(STATE_POINTER)) return;
  const { pid, dir } = JSON.parse(readFileSync(STATE_POINTER, "utf-8")) as { pid: number; dir: string };
  try {
    process.kill(pid, "SIGTERM");
  } catch {
    // already gone
  }
  await new Promise((r) => setTimeout(r, 500));
  rmSync(dir, { recursive: true, force: true });
  rmSync(STATE_POINTER, { force: true });
}
