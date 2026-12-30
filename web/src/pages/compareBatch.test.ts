import { expect, it } from "vitest";
import { compareBatch } from "./compareBatch";
import type { BatchArenaView } from "../api/types";

function fixture(): BatchArenaView {
  return {
    benchmark_id:"run",dataset:"same",scope:"test",batch:{
      critical:{documents:1,truth_fields:1,correct:1,strict_correct:1},
      ocr:{metric:"strict",errors:1,reference_chars:10,micro_cer:0.1},
      files:[{sample:"a",template:"contract",status:"succeeded",pages:2,source_digest_matched:true,
        critical_fields:[{path:"total",status:"correct",strict_match:true,evidence_refs:1,verified_refs:1,evidence_pages:[1],reasons:[]}],
        ocr_pages:[{page:2,reference_chars:10,substitutions:1,deletions:0,insertions:0},
          {page:1,reference_chars:0,substitutions:0,deletions:0,insertions:2}]}]
    }
  };
}

it("requires the same manifest, verified sources, page references and field targets",()=>{
  const a=fixture(),b=fixture();
  expect(compareBatch(a,{...b,dataset:"other"})).toBeNull();
  const doc=b.batch.files[0]!;
  doc.source_digest_matched=false;
  expect(compareBatch(a,b)).toBeNull();
  doc.source_digest_matched=true;
  doc.ocr_pages![0]!.reference_chars=9;
  expect(compareBatch(a,b)).toBeNull();
  doc.ocr_pages![0]!.reference_chars=10;
  doc.critical_fields[0]!.path="tax";
  expect(compareBatch(a,b)).toBeNull();
});
it("pairs by page even when shuffled and detects a strict-match regression",()=>{
  const a=fixture(),b=fixture();
  b.batch.files[0]!.ocr_pages!.reverse();
  b.batch.files[0]!.critical_fields[0]!.strict_match=false;
  const result=compareBatch(a,b);
  expect(result?.pages.map(p=>p.delta)).toEqual([0,0]);
  expect(result?.changed).toHaveLength(1);
});
