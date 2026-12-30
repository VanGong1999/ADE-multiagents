import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { setToken } from "../api/client";
import type { JobSummary } from "../api/types";
import { recoverJobs, resumable, type RecoveryRow } from "./recoverJobs";

const batch = "batch_" + "c".repeat(32);
const jobs: JobSummary[] = ["partial","failed","cancelled"].map((status,i)=>({
  status, batch_id:batch, document_id:"document_"+i, job_id:"job_"+i, result_revision:i===0?1:null,
  error_code:null, profile:"mock", created_at:"", updated_at:"",
}));
const receipt = {batch_id:batch, document_id:"document_0", job_id:"job_next",rerun_of:"job_0",replayed:false};
const send = vi.fn<typeof fetch>();
let rows: RecoveryRow[] = [];
const run = (stop=()=>false) => recoverJobs(jobs,batch,new AbortController().signal,stop,
  row=>{if(row.state!=="sending") rows.push(row);});
beforeEach(()=>{
  setToken("local-test");
  rows=[];
  vi.stubGlobal("fetch",send.mockReset());
});
afterEach(()=>{
  vi.useRealTimers();
  vi.unstubAllGlobals();
  setToken(null);
});

it.each([["document_id","wrong"],["batch_id","wrong"],["job_id","job_0"],
  ["rerun_of","wrong"],["replayed","false"]])("withholds an inconsistent %s",async (key,value)=>{
  send.mockResolvedValueOnce(Response.json({...receipt,[key!]:value}));
  await run();
  expect(rows.map(r=>r.state)).toEqual(["unknown","paused","paused"]);
  expect(rows.every(resumable)).toBe(true);
  expect(send).toHaveBeenCalledTimes(1);
});

it.each([[429,"limited"],[403,"denied"],[503,"unknown"],[408,"unknown"]] as const)(
  "stops after HTTP %i",async (status,state)=>{
    send.mockResolvedValueOnce(Response.json({}, {status}));
    await run();
    expect(rows.map(r=>r.state)).toEqual([state,"paused","paused"]);
    expect(rows.filter(resumable)).toHaveLength(status===403?2:3);
    expect(send).toHaveBeenCalledTimes(1);
  });

it("continues after a file rejection and lets an in-flight request settle on stop",async ()=>{
  send.mockResolvedValueOnce(Response.json({}, {status:422}))
    .mockResolvedValueOnce(Response.json({...receipt,document_id:"document_1",rerun_of:"job_1"}));
  await run(()=>send.mock.calls.length===2);
  expect(rows.map(r=>r.state)).toEqual(["rejected","accepted","paused"]);
  expect(rows.filter(resumable).map(r=>r.job)).toEqual([jobs[2]]);
});

it("discards late responses after switching sessions",async ()=>{
  send.mockImplementationOnce(async ()=>{setToken("replacement");return Response.json(receipt);});
  await run();
  expect(rows).toEqual([]);
  expect(send).toHaveBeenCalledTimes(1);
});

it("bounds a stalled acknowledgement without blindly creating a second job",async ()=>{
  vi.useFakeTimers();
  send.mockImplementationOnce((_,options)=>new Promise<Response>((_,reject)=>{
    options!.signal!.addEventListener("abort",()=>reject(new DOMException("Timeout","AbortError")));
  }));
  const work = run();
  await vi.advanceTimersByTimeAsync(30000);
  await work;
  expect(rows.map(r=>r.state)).toEqual(["unknown","paused","paused"]);
  expect(send).toHaveBeenCalledTimes(1);
});
