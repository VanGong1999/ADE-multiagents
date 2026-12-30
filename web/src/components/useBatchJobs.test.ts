import {expect, it} from "vitest";
import type {JobSummary} from "../api/types";
import {reconcileJobs} from "./useBatchJobs";

const query = new URLSearchParams("batch_id=b&document_id=d1&document_id=d2");
const latest = {job_id:"rerun",document_id:"d2",batch_id:"b",status:"succeeded"} as JobSummary;

it("separates a missing document from a newer run for its neighbor", () => {
  const response = reconcileJobs(query,[latest]);
  expect(response.jobs).toEqual({rerun:latest});
  expect([...response.missing]).toEqual(["d1"]);
  expect(reconcileJobs(query,[]).missing.size).toBe(2);
});

it("also identifies missing legacy jobs without batch ids", () => {
  const response = reconcileJobs(new URLSearchParams("job_id=first&job_id=rerun"),[latest]);
  expect([...response.missing]).toEqual(["first"]);
});

it("rejects unrelated or ambiguous results before enabling queue actions", () => {
  for(const jobs of [
    [{...latest,batch_id:"other"}],
    [{...latest,document_id:"other"}],
    [latest,{...latest,job_id:"older"}],
    [latest,{...latest,document_id:"d1"}],
  ]) expect(()=>reconcileJobs(query,jobs)).toThrow("INVALID_BATCH_RESULT");
});
