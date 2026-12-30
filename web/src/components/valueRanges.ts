// Mark literal text only. Subtotals, dates and quoted values still need human attribution.
const MONEY = /(?<![A-Za-zＡ-Ｚａ-ｚ０-９\d.,，．/+−-])(?:(?:[¥￥]|人民币|RMB|CNY)\s*)?(?:\d{1,3}(?:[,，]\d{3})+|\d{1,15})(?:[.．]\d{2}(?:\s*元整?)?|\s*元整?)(?![A-Za-zＡ-Ｚａ-ｚ０-９\d.．/])(?!\s*[%％])/gu;
const DAY = /(?<![0-9０-９〇零一二三四五六七八九])(?:(?:[0-9０-９](?:[ \t　]*[0-9０-９]){3}|[〇零一二三四五六七八九](?:[ \t　]*[〇零一二三四五六七八九]){3})[ \t　]*年[ \t　]*(?:[0-9０-９]{1,2}|[一二三四五六七八九十](?:[ \t　]*[一二三四五六七八九十])?)[ \t　]*月[ \t　]*(?:[0-9０-９]{1,2}(?:[ \t　]*日)?|[一二三四五六七八九十](?:[ \t　]*[一二三四五六七八九十]){0,2}[ \t　]*日)|[0-9０-９]{4}[ \t　]*([./．／－-])[ \t　]*[0-9０-９]{1,2}[ \t　]*\1[ \t　]*[0-9０-９]{1,2})(?![0-9０-９])/gu;

export function valueRanges(text: string, field: string | null) {
  const pattern = field === "amount" ? MONEY : field === "sign_date" ? DAY : null;
  if (!pattern || text.length > 2048) return [];
  return Array.from(text.matchAll(pattern), hit => ({
    start: hit.index, end: hit.index + hit[0].trimEnd().length,
  })).slice(0, 8);
}

// Visual cues only. Preserve literal offsets, including spaces between OCR characters.
const CUES = /[壹贰叁肆伍陆柒捌玖拾佰仟万亿零〇](?:\s*[壹贰叁肆伍陆柒捌玖拾佰仟万亿零〇]){0,30}\s*[圆元](?:\s*[壹贰叁肆伍陆柒捌玖零〇角分整正]){0,5}|不含税|含税|价税合计|税额|税款|税率|增值税|分期|预付款?|保证金|尾款|违约金|\d{1,3}(?:[.．]\d{1,3})?\s*[%％]/gu;

export type FigureFragment = {part:"head"|"tail"; literal:string};

export function evidenceRanges(text: string, target: string | null, term: string, fragment?:FigureFragment) {
  const field = target?.replace(/^records\[\d+\]\./, "") ?? null;
  const amount = field === "amount" || field === "total";
  const matches = [];
  const i = term ? text.indexOf(term) : -1;
  if (i >= 0) matches.push({start:i, end:i+term.length, kind:"keyword"});
  if (amount && text.length <= 2048) {
    // A verified fragment has a known row boundary. Do not highlight a suffix as a whole price.
    if (fragment?.literal) {
      const {part,literal}=fragment;
      const start=part==="head" ? text.trimEnd().length-literal.length : text.length-text.trimStart().length;
      if(start>=0 && text.startsWith(literal,start))
        matches.push({start,end:start+literal.length,kind:"fragment"});
    }
    for (const hit of text.matchAll(CUES)) {
      if (matches.length >= 16) break;
      matches.push({start:hit.index, end:hit.index+hit[0].length, kind:/[圆元]/.test(hit[0])?"words":"qualifier"});
    }
  }
  const out: {start:number; end:number; kind:string}[] = [];
  for (const segment of [...matches,...valueRanges(text, amount?"amount":field).map(v=>({...v,kind:"figure"}))]) {
    // A matched keyword (e.g. RMB) can cover the prefix of a longer amount.
    let start = segment.start;
    for (const prior of out.slice()) {
      if (start >= prior.end || segment.end <= prior.start) continue;
      if (start < prior.start) out.push({...segment,start,end:prior.start});
      start = prior.end;
    }
    if (start < segment.end) out.push({...segment,start});
    out.sort((a,b)=>a.start-b.start);
  }
  return out;
}
