import {expect,test} from "vitest";
import {textScore} from "./textScore";
import sample from "../../../docs/audit/evidence/phase-38/paired.json?raw";
import high from "../../../docs/audit/evidence/phase-38/paired-300.json?raw";

test("browser metrics reproduce the Python report for both resolutions",()=>{
  for(const raw of [sample,high]) for(const page of JSON.parse(raw).pages) {
    for (const id of ["E01","E09"]){
      const run=page.runs[id];
      const result=textScore(page.reference,run.text);
      expect(result.cer).toBe(run.cer);
      expect(result.wer).toBe(run.wer);
      expect(result.f1).toBeCloseTo(run.numeric.f1,10);
      expect(result.missing).toEqual(run.missing);
      expect(result.extra).toEqual(run.extra);
    }
  }
});
test("numeric significance, empty values, Unicode and bounds",()=>{
  expect(textScore("𠮷1","1").cer).toBe(.5);
  expect(textScore("","").f1).toBeNull();
  expect(textScore("001 001 １２.５０ −５","001 12.5 -5").missing).toEqual(["001","12.50"]);
  expect(()=>textScore("1".repeat(2001),"2")).toThrow();
});
