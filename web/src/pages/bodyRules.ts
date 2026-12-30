export type BodyRule = {first:string; second:string; target:string};
export const blankRule = ():BodyRule=>({first:"",second:"",target:""});
const normalized=(text:string)=>text.normalize("NFKC").toLowerCase().replace(/\s/g,"");
export function validBodyRules(input:unknown):input is BodyRule[] {
  if(!Array.isArray(input)||!input.length||input.length>6)return false;
  const seen=new Set<string>();
  for(const row of input){
    if(!row||typeof row.target!=="string"||!/^(registry:)?[A-Za-z0-9_-]{1,80}$/.test(row.target)||
      ![row.first,row.second].every(s=>typeof s==="string" && s.length<=48 &&
        !/\p{C}/u.test(s) && normalized(s).length>=2))return false;
    const a=normalized(row.first),b=normalized(row.second);
    const key=JSON.stringify([a,b].sort());
    if(a.includes(b)||b.includes(a)||seen.has(key))return false;
    seen.add(key);
  }
  return true;
}
