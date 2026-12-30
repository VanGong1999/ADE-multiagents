import { spawn } from "node:child_process";
import { existsSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const REPO = resolve(dirname(fileURLToPath(import.meta.url)), "..", "..");
export const STATE_POINTER = join(tmpdir(), `omniocr-web-e2e-${process.env.OMNIOCR_E2E_RUN ?? "legacy"}.pointer.json`);

export default async function globalSetup(): Promise<void> {
  const dir = mkdtempSync(join(tmpdir(), "omniocr-web-e2e-"));
  const state = join(dir, "state.json");
  const python = join(REPO, ".venv", "bin", "python");
  const proc = spawn(python, [join(REPO, "tools", "web_e2e_server.py"), "--var", join(dir, "var"), "--state", state, ...(process.env.OMNIOCR_E2E_CPU==="1"?["--cpu"]:[]),
    ...(process.env.OMNIOCR_E2E_PPV5?["--ppocr-models",process.env.OMNIOCR_E2E_PPV5]:[])], {
    cwd: REPO,
    env: {
      PATH: process.env.OMNIOCR_E2E_CPU==="1" && process.env.OMNIOCR_E2E_TESS_BIN
        ? resolve(process.env.OMNIOCR_E2E_TESS_BIN)+":/usr/bin:/bin" : "/usr/bin:/bin",
      ...(process.env.OMNIOCR_SYNTH_FONT_DIR
        ? {OMNIOCR_SYNTH_FONT_DIR:resolve(process.env.OMNIOCR_SYNTH_FONT_DIR)} : {}),
      ...(process.env.OMNIOCR_E2E_CPU==="1" && process.env.OMNIOCR_E2E_PADDLE_DIR
        ? {OMNIOCR_PADDLE_DIR:resolve(process.env.OMNIOCR_E2E_PADDLE_DIR)} : {}),
      HOME: process.env.HOME ?? dir,
      OMNIOCR_WEB_DIST: join(REPO, "web", "dist"),
      PYTHONUNBUFFERED: "1",
      TMPDIR: dir,
      OMNIOCR_PRIVATE_TMP:"1",
    },
    stdio: ["ignore", "pipe", "pipe"],
    detached: false,
  });
  let stderr = "";
  proc.stderr?.on("data", (b: Buffer) => (stderr = (stderr + b.toString()).slice(-4000)));
  const deadline = Date.now() + 60_000;
  while (!existsSync(state)) {
    if (proc.exitCode !== null) throw new Error(`e2e server exited ${proc.exitCode}: ${stderr}`);
    if (Date.now() > deadline) throw new Error(`e2e server did not start: ${stderr}`);
    await new Promise((r) => setTimeout(r, 200));
  }
  const { base } = JSON.parse(readFileSync(state, "utf-8")) as { base: string };
  while (Date.now() < deadline) {
    try {
      if ((await fetch(`${base}/api/v1/health`)).ok) break;
    } catch {
      // not accepting yet
    }
    await new Promise((r) => setTimeout(r, 200));
  }
  writeFileSync(STATE_POINTER, JSON.stringify({ state, pid: proc.pid, dir }));
}
