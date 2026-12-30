// Review literal OCR, never infer a currency, guess a field role or convert units.
// Keep date/time groups intact. Offsets are UTF-16 indices for slicing this same line.
const digits=/[+＋−－-]?[\t \u00a0\u3000]{0,3}(?:\p{Nd}+(?:[.,，．:：/／－-]\p{Nd}+)*|[.．]\p{Nd}+)(?:[\t \u00a0\u3000]{0,3}[%％‰])?/gu;
const gap=String.raw`[^\S\r\n\u2028\u2029]{0,4}`;
const code=String.raw`(?<![A-Z])(?:CNY|RMB|USD|HKD|CAD|AUD|NZD|SGD|EUR|GBP|JPY|KRW|CHF|INR)(?![A-Z])`;
const currency=`(?:人民币|美${gap}[元金]|港${gap}[元币]|日${gap}[元圆]|欧${gap}元|英镑|韩元|澳元|加元|新台币|${code}|[¥￥$＄€£₩₹])`;
const scale=`(?:[百千]${gap}万|千(?![克米瓦赫])|[万亿億萬])`;
const basis=`(?:[/／每]${gap}(?:人次|小时|公斤|平方米|[天日月年季时次吨克件人台套份个张批米]))`;
const before=new RegExp(`(?:[+＋−－-]${gap})?${currency}${gap}$`,"iu");
const after=new RegExp(`^${gap}(?:${scale}${gap})?(?:(?:${currency}|元|圆)${gap})?${basis}?`,"iu");

type Span={left:number; end:number; right:number};

function token(text:string,span:Span){
  const value=text.slice(span.left,span.right);
  // Fold only currency glyph width in the comparison key. Each hit keeps its own spelling.
  const key=value.replaceAll("￥","¥").replaceAll("＄","$");
  return {value,key,offset:span.left};
}

export function* printedNumbers(text:string){
  let prior:Span|undefined;
  for(const match of text.matchAll(digits)){
    const end=match.index+match[0].length;
    const start=end-match[0].trimStart().length;
    // Use bounded windows for the same-line money cues used in revision crosschecks.
    const prefix=before.exec(text.slice(Math.max(0,start-32),start))?.[0]??"";
    const suffix=after.exec(text.slice(end,end+32))?.[0].trimEnd()??"";
    const span:Span={left:start-prefix.length,end,right:end+suffix.length};
    if(prior){
      // A currency between two numbers belongs to only one highlight. Prefer
      // the closer number, keeping it as a prefix on equal spacing.
      if(prior.right>span.left){
        const gapLeft=span.left-prior.end, gapRight=start-prior.right;
        if(gapLeft<gapRight)span.left=start;
        else prior.right=prior.end+text.slice(prior.end,span.left).trimEnd().length;
      }
      yield token(text,prior);
    }
    prior=span;
  }
  if(prior)yield token(text,prior);
}
