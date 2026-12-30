import {describe, expect, it} from "vitest";
import {nextBatchAction, recoveryReason} from "./BatchRecovery";

const job = {
  job_id: "first", status: "partial", result_revision: 1, error_code: null,
  template_result: {reason: "NO_SIGNAL", label:null}
} as const;

describe("batch actions", () => {
  it("sends ambiguous templates and repeated forms to the right review", () => {
    for (const reason of ["NO_SIGNAL","AMBIGUOUS"] as const)
      expect(nextBatchAction({...job, template_result:{reason,label:null}})).toBe("recover.template");
    for (const reason of ["MULTIPLE_RECORDS","MIXED_DOCUMENT"] as const)
      expect(nextBatchAction({...job, template_result:{reason,label:null}})).toBe("recover.split");
  });
  it("does not redirect a failure or historical result to editing", () => {
    expect(nextBatchAction({...job, status:"failed"})).toBeNull();
    expect(nextBatchAction({...job, result_revision:null})).toBeNull();
    expect(nextBatchAction({...job, current_result:{job_id:"other",revision:2}})).toBeNull();
    expect(nextBatchAction({...job, error_code:"ENGINE_TIMEOUT"})).toBeNull();
    expect(nextBatchAction({...job, template_result:{reason:"FAILED_PAGE",label:null}})).toBeNull();
    expect(nextBatchAction({...job, record_summary:{source_revision:1,records:2,skipped:0,fields:4}})).toBeNull();
  });
});

it("links only unsuccessful terminal jobs to recovery", () => {
  for (const status of ["partial","failed","cancelled"])
    expect(recoveryReason(status)).toBe("status."+status);
  for (const status of [undefined,"succeeded","ready","running","unknown"])
    expect(recoveryReason(status)).toBeNull();
});
