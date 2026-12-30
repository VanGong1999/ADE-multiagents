// Typed HTTP client. The API key lives only in memory for this tab: never in localStorage, URLs or
// saved filters. Every blob URL handed to the UI is tracked so sign-out and workspace switches revoke them.

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
    readonly retryable = false,
    readonly details: Record<string, unknown> | null = null,
    readonly requestId: string | null = null,
  ) {
    super(message);
  }
}

export interface Reply<T> {
  data: T;
  etag: string | null;
}

interface Options {
  body?: unknown;
  form?: FormData;
  /** Pre-serialized JSON, sent byte-for-byte (content-addressed imports). */
  rawJson?: string;
  ifMatch?: string | null;
  idempotencyKey?: string;
  signal?: AbortSignal;
}

let token: string | null = null;
let generation = 0;
const blobUrls = new Set<string>();
const listeners = new Set<() => void>();

export function setToken(value: string | null): void {
  generation += 1;
  for (const url of blobUrls) URL.revokeObjectURL(url);
  blobUrls.clear();
  token = value;
}

export function sessionGeneration(): number {
  return generation;
}

export function assertSession(expected: number): void {
  if (generation !== expected) throw new DOMException("Session changed", "AbortError");
}

export function hasToken(): boolean {
  return token !== null;
}

export function onSessionCleared(fn: () => void): () => void {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

export function clearSession(): void {
  setToken(null);
  for (const fn of listeners) fn();
}

export function releaseBlob(url: string): void {
  if (blobUrls.delete(url)) URL.revokeObjectURL(url);
}

function headers(opts: Options): Headers {
  const h = new Headers();
  if (token) h.set("Authorization", `Bearer ${token}`);
  if (opts.body !== undefined || opts.rawJson !== undefined)
    h.set("Content-Type", "application/json");
  if (opts.ifMatch) h.set("If-Match", `"${opts.ifMatch.replace(/"/g, "")}"`);
  if (opts.idempotencyKey) h.set("Idempotency-Key", opts.idempotencyKey);
  return h;
}

async function fail(resp: Response, expected: number): Promise<never> {
  let code = `HTTP_${resp.status}`;
  let message = resp.statusText;
  let retryable = false;
  let details: Record<string, unknown> | null = null;
  let requestId = resp.headers.get("X-Request-ID");
  try {
    const e = (await resp.json()) as Record<string, unknown>;
    code = typeof e.code === "string" ? e.code : code;
    message = typeof e.message === "string" ? e.message : message;
    retryable = e.retryable === true;
    details = (e.details as Record<string, unknown> | undefined) ?? null;
    requestId = typeof e.request_id === "string" ? e.request_id : requestId;
  } catch {
    // non-JSON error body: keep the HTTP status code
  }
  assertSession(expected);
  if (resp.status === 401 && token !== null) clearSession();
  throw new ApiError(resp.status, code, message, retryable, details, requestId);
}

export async function request<T>(
  method: string,
  path: string,
  opts: Options = {},
): Promise<Reply<T>> {
  const expected = sessionGeneration();
  const resp = await fetch(path, {
    method,
    headers: headers(opts),
    body:
      opts.form ??
      opts.rawJson ??
      (opts.body !== undefined ? JSON.stringify(opts.body) : undefined),
    signal: opts.signal,
    credentials: "same-origin",
    cache: "no-store",
  });
  assertSession(expected);
  if (!resp.ok) await fail(resp, expected);
  const etag = resp.headers.get("ETag")?.replace(/"/g, "") ?? null;
  if (resp.status === 204) return { data: undefined as T, etag };
  const data = (await resp.json()) as T;
  assertSession(expected);
  return { data, etag };
}

export const get = <T>(path: string, signal?: AbortSignal) =>
  request<T>("GET", path, { signal });
export const post = <T>(
  path: string,
  body?: unknown,
  extra: Omit<Options, "body"> = {},
) => request<T>("POST", path, { ...extra, body });

export async function artifactUrl(
  artifactId: string,
  signal?: AbortSignal,
): Promise<string> {
  return (await downloadUrl(`/api/v1/artifacts/${encodeURIComponent(artifactId)}`, "GET", { signal })).url;
}

export async function downloadUrl(path: string, method: "GET" | "POST", opts: Options): Promise<{url: string; sha256: string | null; pdfGaps?: number[]}> {
  const expected = sessionGeneration();
  const resp = await fetch(path, {
    method, headers: headers(opts), signal: opts.signal, cache: "no-store",
    body: opts.body === undefined ? undefined : JSON.stringify(opts.body),
  });
  assertSession(expected);
  if (!resp.ok) await fail(resp, expected);
  const blob = await resp.blob();
  assertSession(expected);
  const url = URL.createObjectURL(blob);
  blobUrls.add(url);
  const etag = resp.headers.get("etag");
  const gaps=resp.headers.get("X-OmniOCR-PDF-Gaps");
  const pdfGaps=gaps?.split(",").map(Number).filter(i=>Number.isInteger(i)&&i>=1&&i<=20);
  return { url, ...(pdfGaps?.length?{pdfGaps}:{}), sha256: etag && /^"[a-f0-9]{64}"$/.test(etag) ? etag.slice(1, -1) : null };
}

export function newKey(prefix: string): string {
  const bytes = crypto.getRandomValues(new Uint8Array(12));
  return `${prefix}-${Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("")}`;
}

export function qs(
  params: Record<string, string | number | null | undefined>,
): string {
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(params))
    if (v !== null && v !== undefined && v !== "") p.set(k, String(v));
  const s = p.toString();
  return s ? `?${s}` : "";
}
