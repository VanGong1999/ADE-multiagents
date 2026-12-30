import {expect,it} from "vitest";
import {rankedAttempts} from "./agentTiming";

it("ranks measured attempts independently without treating missing times as zero", () => {
  const base = {node_id:"repair", attempt:1, status:"failed", error_code:null, run_ms:10, queued_ms:0};
  const retry = {...base, attempt:2, status:"succeeded", run_ms:2, queued_ms:30};
  const nodes = [base, retry, {...base, node_id:"other", run_ms:null, queued_ms:-1}];
  expect(rankedAttempts(nodes,"run_ms").map(x=>x.node)).toEqual([base,retry]);
  expect(rankedAttempts(nodes,"queued_ms").map(x=>x.ms)).toEqual([30,0]);
  expect(nodes[0]).toBe(base);
});
