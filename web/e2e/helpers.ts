import { randomUUID } from "node:crypto";
import { readFileSync } from "node:fs";
import { execFileSync } from "node:child_process";
import { basename, join } from "node:path";

import { expect, request, type Page } from "@playwright/test";

import { STATE_POINTER } from "./global-setup";

export interface E2EState {
  base: string;
  keys: {second?:string} & Record<"admin" | "operator" | "reviewer" | "viewer", string>;
  truth: Record<string, Record<string, string>>;
  files: Partial<Record<"unclassified"|"local_empty"|"local_outage"|"local_grid"|"continued_invoice"|"receipt_en"|"takeover_contract"|"retry_contract"|"mixed_records"|"receipt"|"cny_glyph"|"cny_conflict"|"small_amount"|"prefix_amount"|"采购合同-华东"|"采购合同-西南"|"采购合同-华北",string>> & Record<"invoice_ref" | "invoice_gap" | "hybrid_multi" | "hybrid" | "contract" | "contract_conflict" | "contract_gap" | "contract_long" | "table" | "invoice", string>;
}

export function state(): E2EState {
  const { state: path } = JSON.parse(readFileSync(STATE_POINTER, "utf-8")) as { state: string };
  return JSON.parse(readFileSync(path, "utf-8")) as E2EState;
}

export async function api<T>(key: string, method: string, path: string, body?: unknown): Promise<T> {
  const r = await fetch(state().base + path, {
    method,
    headers: { Authorization: `Bearer ${key}`, ...(body ? { "Content-Type": "application/json" } : {}) },
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!r.ok && r.status !== 204) throw new Error(`${method} ${path} -> ${r.status} ${await r.text()}`);
  return (r.status === 204 ? undefined : await r.json()) as T;
}

export async function login(page: Page, key: string): Promise<void> {
  await page.goto(`${state().base}/app/`);
  await page.locator("#api-key").fill(key);
  await page.locator("form button[type=submit]").click();
  await expect(page.locator("header.topbar")).toBeVisible();
}

export async function waitJob(key: string, jobId: string, seconds = 90): Promise<string> {
  const deadline = Date.now() + seconds * 1000;
  for (;;) {
    const j = await api<{ status: string }>(key, "GET", `/api/v1/jobs/${jobId}`);
    if (["succeeded", "partial", "failed", "cancelled"].includes(j.status)) return j.status;
    if (Date.now() > deadline) throw new Error(`job ${jobId} stuck in ${j.status}`);
    await new Promise((r) => setTimeout(r, 300));
  }
}

/** Buttons and links must expose a name to assistive technology. */
export async function unnamedControls(page: Page): Promise<string[]> {
  return page.evaluate(() =>
    [...document.querySelectorAll("button, a[href], input, select, textarea")]
      .filter((el) => (el as HTMLElement).offsetParent !== null)
      .filter((el) => {
        const label =
          el.getAttribute("aria-label") ||
          el.getAttribute("title") ||
          (el.id && document.querySelector(`label[for="${el.id}"]`)?.textContent) ||
          el.closest("label")?.textContent ||
          el.textContent;
        return !label || !label.trim();
      })
      .map((el) => el.outerHTML.slice(0, 120)),
  );
}

export async function uploadJob(key: string, file: string, options?: unknown, batchKey?:string): Promise<string> {
  const type = /\.jpe?g$/i.test(file) ? "image/jpeg" : /\.png$/i.test(file) ? "image/png" : "application/pdf";
  // Isolate uploads from stale polling sockets after CPU fixture generation.
  const client = await request.newContext();
  try {
    const r = await client.post(`${state().base}/api/v1/jobs`, {
      headers: { Authorization: `Bearer ${key}`, "Idempotency-Key": `e2e-${randomUUID()}` },
      multipart: {
        file: {name:basename(file), mimeType:type, buffer:readFileSync(file)},
        ...(batchKey ? {batch_key:batchKey} : {}),
        ...(options ? {options:JSON.stringify(options)} : {}),
      },
    });
    if (r.status() !== 202) throw new Error(`upload -> ${r.status()} ${await r.text()}`);
    return ((await r.json()) as { job_id: string }).job_id;
  } finally {
    await client.dispose();
  }
}

export function macTesseract555() {
  return process.platform==="darwin" && process.arch==="arm64" &&
    execFileSync(join(process.env.OMNIOCR_E2E_TESS_BIN??"/usr/bin","tesseract"),["--version"],
      {encoding:"utf8"}).split("\n")[0]?.trim()==="tesseract 5.5.5";
}
