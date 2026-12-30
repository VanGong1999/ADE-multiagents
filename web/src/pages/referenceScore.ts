export const names = ["contract_no","party_a","party_b","amount","sign_date","signer"] as const;
export type Field = (typeof names)[number];
export type Answer = {state:"value"; value:string; page:number} | {state:"absent"|"unclear"};
type Status = "correct"|"wrong"|"missing"|"inserted"|"absent";
type Outcome = {status:Status; strict:boolean; page_match:boolean|null; conflict:boolean};
export type Score = {
  unscored:number;
  document_match:boolean|null;
  counts:Record<Status|"truth"|"unsupported",number>;
  fields:Partial<Record<Field,Outcome>>;
};
export type Progress = {
  id:string;
  state:"unavailable"|"first"|"second"|"disputed"|"agreed"|"resolved";
  submitted:boolean;
  action:"label"|"resolve"|null;
  score:Score|null;
};
export type Entry = Progress & {filename:string; copies:number};
export type Source = Progress & {
  revision_sha256:string;
  pages:string[];
  conflicts:Partial<Record<Field,Answer[]>>;
};

export function summarize(entries: Pick<Progress,"score"|"state">[]) {
  const total = {done:0, disputed:0, correct:0, truth:0, missing:0, wrong:0, inserted:0, unscored:0,
    grounded:0, unsupported:0, documents:0, matched:0};
  for (const {score,state} of entries) {
    if (state==="disputed") total.disputed++;
    if (!score) continue;
    total.done++;
    total.unscored+=score.unscored;
    for (const key of ["correct","truth","missing","wrong","inserted","unsupported"] as const) total[key]+=score.counts[key];
    for (const field of Object.values(score.fields)) if (field.page_match===true) total.grounded++;
    if (score.document_match!==null) total.documents++;
    if (score.document_match) total.matched++;
  }
  return total;
}
