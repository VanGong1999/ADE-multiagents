// Unicode scalar distance with linear row storage. The local editor never sends text to the API.
function distance(a:string[], b:string[]) {
  const row = Array.from({length:b.length+1},(_,i)=>i);
  for(let i=1;i<=a.length;i++){
    let prev = i-1;
    row[0]=i;
    for(let j=1;j<=b.length;j++){
      const above = row[j]!;
      row[j] = a[i-1]===b[j-1]?prev:1+Math.min(above,row[j-1]!,prev);
      prev=above;
    }
  }
  return row[b.length]!;
}
function tokens(text:string) {
  const pattern = /(?:(?<![a-zA-Z0-9])[-+])?(?:[0-9]{1,3}(?:,[0-9]{3})+(?![0-9,])|[0-9]+)(?:\.[0-9]+)?/g;
  const values = (text.normalize("NFKC").replaceAll("−","-").match(pattern)??[]);
  return values.map(v=>v.replaceAll(",",""));
}
function difference(a:string[],b:string[]) {
  const counts = new Map<string,number>();
  for (const v of b) counts.set(v,(counts.get(v)??0)+1);
  return a.filter(v=>{
    const left = counts.get(v)??0;
    if (!left) return true;
    counts.set(v,left-1);
    return false;
  });
}
export function textScore(reference:string,hypothesis:string){
  if (Math.max(reference.length,hypothesis.length)>2000) throw new RangeError();
  const expected=tokens(reference), actual=tokens(hypothesis);
  const missing=difference(expected,actual), extra=difference(actual,expected);
  const tp=expected.length-missing.length;
  const chars=Array.from(reference), words=reference.split(/\s+/).filter(Boolean);
  return {
    cer:chars.length?distance(chars,Array.from(hypothesis))/chars.length:null,
    wer:words.length?distance(words,hypothesis.split(/\s+/).filter(Boolean))/words.length:null,
    missing,extra,
    precision:actual.length?tp/actual.length:null,
    recall:expected.length?tp/expected.length:null,
    f1:expected.length+actual.length?2*tp/(expected.length+actual.length):null,
  };
}
