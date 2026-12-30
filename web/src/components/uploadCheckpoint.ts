import { post, request } from "../api/client";
import type { Me, SchemaRow } from "../api/types";

type Settings = {
  mode: "balanced" | "fast" | "accurate" | "audit";
  languages: "auto" | "chi_sim" | "chi_sim+eng" | "eng";
  engines?: string[];
  dpi?: number;
  page_parallelism?: 2;
  native_text?: "auto" | "verify" | "off";
  deskew?: true;
  scan_recovery?: true;
  auto_orient?: true;
  high_res_roi?: true;
  auto_template?: true;
};
export interface Slot {
  key: string;
  fingerprint: string;
  settings: Settings;
  template?: string;
  registry?: string;
}
export interface Checkpoint {
  batchKey: string;
  expires: number;
  slots: Slot[];
}
type Receipt = { job_id: string; document_id: string };
export interface Resolution {
  batch_id: string;
  received: (Receipt & {index: number})[];
  removed: number[];
}

const lifetime = 12 * 60 * 60 * 1000;
const storageKey = (me: Me) =>
  "omniocr.upload.v1:" + JSON.stringify([me.tenant_id, me.workspace_id, me.principal_id]);
const identifier = (v: unknown) => typeof v === "string" && /^[A-Za-z0-9_-]{1,80}$/.test(v);
const keysOnly = (o: object, keys: string[]) => Object.keys(o).every(k => keys.includes(k));
const flags = ["deskew", "scan_recovery", "auto_orient", "high_res_roi", "auto_template"];

function validSlot(slot: Slot) {
  const s = slot?.settings;
  return !!s && keysOnly(slot, ["key","fingerprint","settings","template","registry"]) &&
    typeof slot.key === "string" && /^web-upload-[a-f0-9]{24}$/.test(slot.key) &&
    typeof slot.fingerprint === "string" && /^[0-9a-f]{64}$/.test(slot.fingerprint) &&
    (slot.registry === undefined || identifier(slot.registry)) &&
    (slot.template === undefined || identifier(slot.template)) &&
    [slot.registry, slot.template, s.auto_template].filter(Boolean).length <= 1 &&
    keysOnly(s, ["mode","languages","engines","dpi","native_text","page_parallelism",...flags]) &&
    flags.every(f => !Object.hasOwn(s,f) || s[f as keyof Settings] === true) &&
    ["balanced","fast","accurate","audit"].includes(s.mode) &&
    ["auto","chi_sim+eng","eng","chi_sim"].includes(s.languages) &&
    (s.native_text === undefined || ["verify","off","auto"].includes(s.native_text)) &&
    (s.dpi === undefined || [120,200,250,300,400].includes(s.dpi)) &&
    (!s.high_res_roi || s.dpi === undefined) &&
    (s.page_parallelism===undefined || (s.page_parallelism===2 &&
      (!s.engines || (Array.isArray(s.engines) && s.engines.length===1 && ["E09","E10","FIXTURE"].includes(s.engines[0]!))))) &&
    (s.engines === undefined || (Array.isArray(s.engines) && s.engines.length > 0 &&
      s.engines.length <= 10 && new Set(s.engines).size === s.engines.length &&
      s.engines.every(v => typeof v === "string" && /^(FIXTURE|E0[1-9]|E10)$/.test(v))));
}

export function parseCheckpoint(raw: string, now = Date.now()): Checkpoint | null {
  if (raw.length > 32768) return null;
  try {
    const value: Checkpoint = JSON.parse(raw);
    return keysOnly(value, ["batchKey","expires","slots"]) &&
      typeof value.batchKey === "string" && /^upload-group-[a-f0-9]{24}$/.test(value.batchKey) &&
      Number.isSafeInteger(value.expires) && value.expires > now && value.expires <= now + lifetime &&
      Array.isArray(value.slots) && value.slots.length > 0 && value.slots.length <= 20 &&
      value.slots.every(validSlot) && new Set(value.slots.map(s => s.key)).size === value.slots.length
      ? value : null;
  } catch { return null; }
}

export function readCheckpoint(me: Me) {
  try {
    const raw = sessionStorage.getItem(storageKey(me));
    if (!raw) return null;
    const saved = parseCheckpoint(raw);
    if (!saved) sessionStorage.removeItem(storageKey(me));
    return saved;
  } catch { return null; }
}

export function writeCheckpoint(me: Me, saved: Checkpoint | null) {
  try {
    if (!saved) sessionStorage.removeItem(storageKey(me));
    else {
      const raw = JSON.stringify(saved);
      if (!parseCheckpoint(raw)) return false;
      sessionStorage.setItem(storageKey(me), raw);
    }
    return true;
  } catch { return false; }
}

// File name and bytes participate in the match. Only the per-batch digest is stored.
// Hash sequential chunks to avoid buffering an entire batch of high-resolution scans.
const chunk = 2 ** 21;
const digest = async (bytes: BufferSource) => new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
export async function fingerprint(file: File, batch: string, signal: AbortSignal) {
  signal.throwIfAborted();
  if (file.size > 100 * 2 ** 20) throw new RangeError("FILE_TOO_LARGE");
  const data = new Uint8Array(32 * (1 + Math.ceil(file.size / chunk)));
  data.set(await digest(new TextEncoder().encode(JSON.stringify([batch,file.name,file.size]))));
  for (let pos = 0; pos < file.size; pos += chunk) {
    signal.throwIfAborted();
    data.set(await digest(await file.slice(pos, pos + chunk).arrayBuffer()), 32 * (1 + pos / chunk));
  }
  signal.throwIfAborted();
  return Array.from(await digest(data), n => n.toString(16).padStart(2,"0")).join("");
}

type Plan = { file: File; key: string; serialized: string; registry?: string };
export async function checkpoint(batchKey: string, plans: Plan[], signal: AbortSignal): Promise<Checkpoint> {
  const slots: Slot[] = [];
  for (const plan of plans) {
    const {schema,...settings} = JSON.parse(plan.serialized);
    if (schema && !schema.template && !plan.registry) throw new Error("SCHEMA_MISSING");
    slots.push({key:plan.key, settings, template:schema?.template, registry:plan.registry,
      fingerprint:await fingerprint(plan.file,batchKey,signal)});
  }
  return {batchKey, slots, expires:Date.now() + lifetime};
}

export function restoreSettings(slot: Slot, schemas: SchemaRow[]) {
  const version = schemas.find(s => s.id === slot.registry && s.status === "published");
  if (slot.registry && !version) return null;
  const schema = version ? {name:version.name, version:version.version} :
    slot.template ? {template:slot.template} : undefined;
  return JSON.stringify({...slot.settings, schema});
}

export async function resolveUploads(batchKey: string, slots: {key: string}[], signal: AbortSignal) {
  const {data} = await post<Resolution>("/api/v1/batches/resolve-uploads",
    {batch_key:batchKey,keys:slots.map(s => s.key)}, {signal});
  return data;
}

export async function sendUpload(file: File, batchKey: string, key: string, serialized: string, signal: AbortSignal) {
  const form = new FormData();
  form.set("file", file);
  form.set("batch_key", batchKey);
  form.set("options", serialized);
  const {data} = await request<Receipt & {batch_id:string}>("POST", "/api/v1/jobs",
    {form, idempotencyKey:key, signal});
  return data;
}
