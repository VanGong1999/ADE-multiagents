import {expect,it} from "vitest";
import type {Atom,Page,Reading} from "../api/types";
import {lineReadings,pageCounts} from "./readingRows";

it("keeps page counts independent of repeated IDs, whitespace and numeric punctuation",()=>{
  const candidates:Reading[]=[];
  const pages=[["12，300.00","12.300.00"],["A  04","A 04"],["甲","乙"]].map((texts,page_index)=>{
    const ids=texts.map((text,n)=>{
      const candidate_id=`line_${page_index}_${n}`;
      candidates.push({candidate_id,engine_id:n?"E09":"E10",page_index,
        text,granularity:"line",localization:"native"} as Reading);
      return candidate_id;
    });
    const atom={atom_id:"a"+page_index,kind:"line",page_index,candidate_ids:[...ids,...ids]} as Atom;
    return {page_index,atoms:[atom]} as Page;
  });
  const counts=pageCounts(lineReadings({pages,candidates}));
  expect(counts.get(0)?.numbers).toBe(1);
  expect(counts.get(1)?.equal).toBe(1);
  expect(counts.get(2)?.different).toBe(1);
  expect(counts.get(3)).toBeUndefined();
});
