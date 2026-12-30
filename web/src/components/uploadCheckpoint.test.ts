import { expect, it } from "vitest";
import type { SchemaRow } from "../api/types";
import { checkpoint, fingerprint, parseCheckpoint, restoreSettings } from "./uploadCheckpoint";

const signal = new AbortController().signal;
const batchKey = "upload-group-"+"a".repeat(24);
const key = "web-upload-"+"b".repeat(24);
const settings = {mode:"accurate", languages:"chi_sim", dpi:300, engines:["E09","E10"], deskew:true};
const slot = {key, settings, fingerprint:"3".repeat(64)};
const saved = {batchKey,slots:[slot],expires:Date.now()+60_000};
const parse = (value:unknown) => parseCheckpoint(JSON.stringify(value));

it("keeps schema names and file names out of session storage, requires the published version", async ()=>{
  const file = new File(["body"],"sensitive.pdf");
  const serialized = JSON.stringify({...settings,schema:{name:"private-contract",version:7}});
  const raw = await checkpoint(batchKey,[{key,file,serialized,registry:"schema_7"}],signal);
  expect(JSON.stringify(raw)).not.toMatch(/sensitive|private-contract|body/);
  const plan = parse(raw)!.slots[0]!;
  const row = {id:"schema_7",status:"published",name:"private-contract",version:7} as SchemaRow;
  expect(restoreSettings(plan,[row])).toBe(serialized);
  expect(restoreSettings(plan,[{...row,status:"revoked"}])).toBeNull();
  expect(restoreSettings(plan,[])).toBeNull();
});

it("binds all chunks, file name and upload group and honors cancellation",async ()=>{
  const prefix = "a".repeat(2**21);
  const file = new File([prefix,"x"],"one.pdf");
  const original = await fingerprint(file,batchKey,signal);
  expect(await fingerprint(new File([prefix,"y"],file.name),batchKey,signal)).not.toBe(original);
  expect(await fingerprint(new File([file],"two.pdf"),batchKey,signal)).not.toBe(original);
  expect(await fingerprint(file,batchKey+"a",signal)).not.toBe(original);
  await expect(fingerprint(file,batchKey,AbortSignal.abort())).rejects.toThrow();
});

it("accepts 20 identical fingerprints with distinct idempotency keys",()=>{
  const slots = Array.from({length:20},(_,i)=>({...slot,key:"web-upload-"+String(i).padStart(24,"0")}));
  expect(parse({...saved,slots})?.slots).toEqual(slots);
  expect(parse({...saved,slots:[...slots,slot]})).toBeNull();
  expect(parse({...saved,slots:[slot,slot]})).toBeNull();
});
it("rejects expired or corrupted records",()=>{
  expect(parseCheckpoint("no")).toBeNull();
  expect(parse({...saved,expires:Date.now()})).toBeNull();
  expect(parse({...saved,batchKey:"other"})).toBeNull();
  expect(parse({...saved,slots:[]})).toBeNull();
  expect(parse({...saved,slots:[{...slot,template:"vat_invoice",registry:"evil"}]})).toBeNull();
});
it.each([{engines:["unknown"]},{languages:""},{dpi:5000},{high_res_roi:true},{native_text:"foo"},
  {auto_orient:"yes"},{schema:{}},{prompt:"run"},{tools:[]},{engines:["E01","E01"]}])(
  "rejects unexpected options %j",options=>{
    expect(parse({...saved,slots:[{...slot,settings:{...settings,...options}}]})).toBeNull();
  });
