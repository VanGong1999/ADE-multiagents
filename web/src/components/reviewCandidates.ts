import type {EvidenceReceipt,ReviewItem} from "../api/types";

export function validReviewDate(value:string) {
  const parts = /^([0-9]{4})-(0[1-9]|1[0-2])(?:-([0-9]{2}))?$/.exec(value);
  if (!parts || parts[1] === "0000") return false;
  if (!parts[3]) return true;
  const day = new Date(value+"T00:00:00Z");
  return Number.isFinite(day.getTime()) && day.toISOString().slice(0,10) === value;
}

export function invoiceNotice(reasons:string[], option:{invoice_reference?:boolean}) {
  if (option.invoice_reference) return "review.invoiceReference";
  if (option.invoice_reference === undefined && reasons.includes("INVOICE_REFERENCE")) return "review.invoiceUnknown";
  return null;
}

// Display only sources actually observed in the current review receipt.
export function candidateLinks(item:Pick<ReviewItem,"atom_id"|"source_field">,
  receipt:Pick<EvidenceReceipt,"hits"|"alternatives">) {
  const original=item.source_field;
  const options=[
    ...(original && item.atom_id ? [{atom_id:item.atom_id,raw:original.raw,value:original.normalized,primary:true,invoice_reference:false}]:[]),
    ...(receipt.alternatives??[]).map(a=>({...a,primary:false})),
  ];
  const seen = new Set<string>();
  type Choice = typeof options[number] & {
    index:number; page:number; span?:[number,number]; partyOnly?:boolean; party?:"party_a"|"party_b";
  };
  return options.flatMap((option):Choice[]=>{
    const index=receipt.hits.findIndex(h=>h.atom_id===option.atom_id);
    const hit=receipt.hits[index];
    if(!hit || (option.raw==null && option.value==null))return [];
    // One line may contain two identical literals printed for different parties.
    // Only index roles whose offsets and literal were observed on this receipt.
    const links:Choice[]=[];
    for(const role of hit.signing_roles??[]) {
      if(!signingExcerpt(hit,option.raw,role.span))continue;
      if(role.primary && !option.primary)continue;
      const key=JSON.stringify([index,...role.span]);
      if(seen.has(key))continue;
      seen.add(key);
      links.push({...option,index,page:hit.page_index,span:role.span,partyOnly:role.party_only,
        primary:role.primary});
    }
    if(links.length)return links.sort((a,b)=>Number(b.primary)-Number(a.primary));
    if(hit.signing_roles?.some(role=>signingExcerpt(hit,option.raw,role.span)))return [];
    const key=JSON.stringify([index,option.raw,option.value]);
    if(seen.has(key))return [];
    seen.add(key);
    const number=hit.contract_number;
    const party=number && number.page_index===hit.page_index && number.raw===option.raw &&
      hit.text.includes(number.label) && hit.text.includes(number.raw) ? number.party : undefined;
    return [{...option,index,page:hit.page_index,party}];
  });
}

// Compare only calendar values. A month can neither prove nor contradict a day within it.
export function signingRelation(base?:string|null, other?:string|null) {
  if(!base || !other || !validReviewDate(base) || !validReviewDate(other)) return "unclear";
  if(base===other)return base.length===7?"monthPair":"sameDay";
  if(base.slice(0,7)===other.slice(0,7) && base.length!==other.length)return "partial";
  return "different";
}

export function signingExcerpt(hit:Pick<EvidenceReceipt["hits"][number],"text"|"signing_spans">|undefined,raw?:string|null,span?:[number,number]) {
  if(!hit?.signing_spans || !raw || hit.text.length>16384)return null;
  const text=Array.from(hit.text);
  const matches=hit.signing_spans.filter(([lo,hi])=>
    (!span || (span[0]===lo && span[1]===hi)) && Number.isSafeInteger(lo)&&Number.isSafeInteger(hi)&&lo>=0&&lo<hi&&hi<=text.length&&
    text.slice(lo,hi).join("")===raw);
  if(matches.length!==1 || !matches[0])return null;
  const [lo,hi]=matches[0];
  const before=text.slice(0,lo).join("");
  const label=before.match(/(?:(?:[甲乙丙丁]\s*方|供方|需方|买方|卖方|采购方|供应方|采购人|供应商|供货方|委托方|受托方|发包方|承包方|本?合同|本?协议)(?:的|[（(](?:盖章|签章|签字)[）)])?\s*[:：]?\s*)?签\s*[订署约]\s*(?:日\s*期|时\s*间)\s*(?:[（(][^()（）]{1,16}[）)])?\s*[:：为]?\s*$/u);
  return {before,raw,after:text.slice(hi).join(""),label:label?.[0].trim().replace(/[:：为]$/u,"").trim()};
}
