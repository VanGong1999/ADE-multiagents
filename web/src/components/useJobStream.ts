import { useEffect, useState } from "react";

import { ApiError, get, post } from "../api/client";
import type { JobDetail } from "../api/types";

export interface StreamState {
  job: JobDetail | null;
  error: unknown;
  reconnecting: boolean;
  waitingForWriter: boolean;
  attempt: number;
  retry: () => void;
}

const TERMINAL = new Set(["succeeded", "partial", "failed", "cancelled"]);

const JOB_STATES = ["queued", "running", "cancelling", "succeeded", "partial", "failed", "cancelled", "rerun", "stopped"];
const NODE_STATES = [
  "started",
  "succeeded",
  "partial",
  "blocked",
  "failed",
  "cancelled",
  "skipped",
  "retry_scheduled",
  "lease_expired",
  "late_result_ignored",
];
/** SSE event names are the server's `JobEvent.kind`; unnamed `message` events are accepted too. */
export const EVENT_KINDS = [
  "message",
  ...JOB_STATES.map((s) => `job.${s}`),
  ...NODE_STATES.map((s) => `node.${s}`),
];

export const MAX_RECONNECTS = 6;

export function reconnectDelay(error: unknown, attempt: number): number | null {
  if (attempt < 1 || attempt > MAX_RECONNECTS) return null;
  let floor=0;
  if (error instanceof ApiError) {
    if (![408,429,500,502,503,504].includes(error.status)) return null;
    const seconds=error.details?.retry_after_s;
    if (typeof seconds==="number" && Number.isFinite(seconds)) {
      if (seconds>60) return null;
      floor=seconds*1000;
    }
  } else if (!(error instanceof TypeError)) return null;
  return Math.max(floor, Math.min(10_000, 500 * 2 ** (attempt-1)));
}

const initial = {job:null,error:null,reconnecting:false,waitingForWriter:false,attempt:0};

/** A new EventSource cannot set Last-Event-ID. Resume from the authoritative snapshot.
 * Never retry a business write: the only POST here issues a short-lived stream token. */
export function useJobStream(jobId: string): StreamState {
  const [state,setState]=useState<Omit<StreamState,"retry">>(initial);
  const [generation,restart]=useState(0);
  useEffect(()=>{
    let closed=false;
    let source:EventSource|null=null;
    let timer:number|undefined;
    let failures=0;
    let seen=0;
    let request:AbortController|undefined;
    let pending=false;
    let refreshing=false;
    const path=`/api/v1/jobs/${jobId}`;
    setState(initial);

    function disconnect() {
      source?.close();
      source=null;
      request?.abort();
      request=undefined;
      if (timer!==undefined) window.clearTimeout(timer);
      timer=undefined;
      refreshing=false;
      pending=false;
    }

    function recover(error:unknown) {
      if (closed) return;
      disconnect();
      const attempt=++failures;
      const delay=reconnectDelay(error,attempt);
      if (delay===null) {
        setState({...initial,error});
        return;
      }
      const waitingForWriter=error instanceof ApiError && error.code==="DATABASE_READ_ONLY";
      const hide=waitingForWriter || (error instanceof ApiError &&
        (error.code.startsWith("LEDGER_") || error.code==="RESTORE_LEDGER_PENDING"));
      setState(s=>({...(hide ? initial : s),error:null,reconnecting:true,waitingForWriter,attempt}));
      timer=window.setTimeout(()=>void snapshot(true),delay);
    }

    function queueSnapshot() {
      if (refreshing) { pending=true; return; }
      if (timer===undefined) timer=window.setTimeout(()=>void snapshot(false),250);
    }

    function listen(token:string,after:number) {
      const es=new EventSource(`${path}/events?stream_token=${encodeURIComponent(token)}&max_seconds=120&after_seq=${after}`);
      source=es;
      const opened=Date.now();
      es.onopen=()=>{
        if (source===es) setState(s=>({...s,reconnecting:false,attempt:0}));
      };
      const event=(ev:MessageEvent<string>)=>{
        const seq=Number(ev.lastEventId);
        if (source!==es || !Number.isSafeInteger(seq) || seq<=seen) return;
        seen=seq;
        failures=0;
        queueSnapshot();
      };
      for (const kind of EVENT_KINDS) es.addEventListener(kind,event);
      es.addEventListener("end",()=>{
        if (es!==source) return;
        disconnect();
        void snapshot(true);
      });
      es.onerror=(ev)=>{
        if (es!==source) return;
        if (ev instanceof MessageEvent) {
          // The server revoked the credential or invalidated its restore gate.
          // Do not display cached data while access is rechecked.
          if (ev.data?.includes("CREDENTIAL_REVOKED") || ev.data?.includes("RESTORE_REQUIRED")) {
            setState(initial);
          }
        }
        if (Date.now()-opened>=30_000) failures=0;
        recover(new TypeError("Event stream interrupted"));
      };
    }

    async function snapshot(subscribe:boolean) {
      if (closed) return;
      timer=undefined;
      refreshing=true;
      const controller=new AbortController();
      request=controller;
      const {signal}=controller;
      const timeout=window.setTimeout(()=>controller.abort(),15_000);
      try {
        const {data:job}=await get<JobDetail>(path,signal);
        if (closed || request!==controller) return;
        if (job.job_id!==jobId || !Number.isSafeInteger(job.last_event_id) || job.last_event_id<0)
          throw new Error("Invalid job snapshot");
        const done=TERMINAL.has(job.status);
        seen=subscribe ? job.last_event_id : Math.max(seen,job.last_event_id);
        setState(s=>({...s,job,error:null,waitingForWriter:false,
          reconnecting:!done && s.reconnecting,attempt:done ? 0 : s.attempt}));
        if (done) { disconnect(); return; }
        if (subscribe) {
          const {data}=await post<{token:string}>(path+"/events/token",undefined,{signal});
          if (closed || request!==controller) return;
          listen(data.token,job.last_event_id);
        }
      } catch (error) {
        if (!closed && request===controller) recover(signal.aborted ? new TypeError("Snapshot timed out") : error);
      } finally {
        window.clearTimeout(timeout);
        if (request===controller) {
          request=undefined;
          refreshing=false;
          if (pending) { pending=false; queueSnapshot(); }
        }
      }
    }

    void snapshot(true);
    return ()=>{closed=true;disconnect();};
  },[jobId,generation]);
  const visible=state.job && state.job.job_id!==jobId ? initial : state;
  return {...visible,retry:()=>restart(n=>n+1)};
}
