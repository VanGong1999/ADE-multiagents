import type {JobResult} from "../api/types";

export interface TrialResult {
  text:string;
  exact:boolean;
}

export function trialResult(
  result:Pick<JobResult,"job_id"|"status"|"partial"|"document">,
  id:string, engine:string, expected:string[],
):TrialResult|null {
  const readings=result.document.candidates;
  if(result.job_id!==id || result.status!=="succeeded" || result.partial ||
    result.document.pages.length!==1 || !readings?.length ||
    readings.some(r=>r.engine_id!==engine || r.page_index!==0 || r.granularity!=="line" || !r.text.trim())) return null;
  const text=readings.map(r=>r.text).join("\n");
  // Preserve punctuation, case, order and repeated lines. Compare only visible first readings.
  return {text,exact:text.replace(/\s/g,"")===expected.join("").replace(/\s/g,"")};
}
