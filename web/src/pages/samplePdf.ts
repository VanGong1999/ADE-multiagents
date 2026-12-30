import receiptData from "../../../docs/audit/evidence/phase-39/paired.json?raw";
import manifest from "../../../docs/audit/evidence/phase-38/paired.json?raw";

const pdfs = import.meta.glob<string>("../assets/eval/*.pdf", {eager:true, query:"?url", import:"default"});
export function samplePdf(id: number) {
  return pdfs[`../assets/eval/p${id}.pdf`]!;
}

export const receiptReport=JSON.parse(receiptData) as {
  summary:Record<string,{critical_correct:number;critical:number;attempts:number;critical_exact:number;false_fills:number;absent:number;held_docs:number;truth_rows:number;matched:number;p50_ms:number;p95_ms:number}>;
  records:{seed:number;source:string;route:string;variant:{english?:boolean};rate:string|null;expected_rate:string|null;holds:string[]}[];
};
export const receipts=receiptReport.records.filter(r=>r.route==="auto");
export function receiptPdf(seed:number){
  return pdfs[`../assets/eval/receipt-${seed}.pdf`]!;
}
export async function benchmarkFiles(signal: AbortSignal, receipt=false) {
  const {pages} = JSON.parse(manifest) as {pages:{id:number;source:string}[]};
  const files: File[] = [];
  for (const {id,source} of (receipt?receipts.map(r=>({id:r.seed,source:r.source})):pages)) {
    const response = await fetch(receipt?receiptPdf(id):samplePdf(id), {signal, mode:"same-origin", redirect:"error"});
    if (!response.ok) throw new Error("SAMPLE_UNAVAILABLE");
    const bytes = await response.arrayBuffer();
    const digest = new Uint8Array(await crypto.subtle.digest("SHA-256",bytes));
    if (Array.from(digest, x => x.toString(16).padStart(2,"0")).join("") !== source)
      throw new Error("SAMPLE_DIGEST_MISMATCH");
    files.push(new File([bytes],receipt?`receipt-${id}.pdf`:`synthetic-${id}.pdf`,{type:"application/pdf"}));
  }
  return files;
}
