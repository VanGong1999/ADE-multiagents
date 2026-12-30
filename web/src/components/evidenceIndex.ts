import type { Atom, Page } from "../api/types";

const visual = ["figure","caption","formula","checkbox","stamp","signature","table"] as const;
const kinds = [...visual,"line","block","cell"] as const;
type Kind = (typeof kinds)[number];
export type EvidenceScope = "all" | "visual" | "price" | "signing" | "seals" | "charts";
const compact = (s:string) => s.normalize("NFKC").toLowerCase().replace(/\s+/g,"");
const price = /总价|总金额|合同金额|合同价格|价款|含税|大写|付款|分期|补充协议|total|installment|payment/;
const signing = /签名|签字|签署|签章|盖章|授权代表|法定代表人|委托代理人|signature|signedby|authorizedrepresentative/;

function activeAtoms(page:Page){
    const atoms=new Map(page.atoms.map(a=>[a.atom_id,a]));
    // A discarded parent invalidates its descendants as well.
    const active=page.atoms.filter(a=>{
      let node:Atom|undefined=a;
      for(let i=0;node && i<8;i++){
        if(node.attributes?.superseded_by) return false;
        node=node.parent_id?atoms.get(node.parent_id):undefined;
      }
      return !node;
    });
    return {atoms,active};
}

export function transcriptRows(page:Page){
  const {active}=activeAtoms(page);
  const rows=active.filter(a=>a.kind==="line"||(a.kind==="block"&&a.attributes?.text_unit===true));
  const parents=new Set(rows.map(a=>a.parent_id));
  const cells=active.filter(a=>a.kind==="cell"&&!parents.has(a.atom_id)&&a.attributes?.content==="text"&&
    a.candidate_ids?.length&&a.text_span&&a.text&&a.text_span[1]-a.text_span[0]===Array.from(a.text).length);
  if(cells.length)return [...rows,...cells].sort((a,b)=>(a.text_span?.[0]??Infinity)-(b.text_span?.[0]??Infinity));
  return rows.sort((a,b)=>(a.reading_order??0)-(b.reading_order??0));
}

export function documentEvidence(pages:Page[], scope:EvidenceScope, input:string) {
  const query=compact(input);
  if (scope==="all" && !query) return [];
  return pages.flatMap(page=>{
    if (page.outcome==="failed") return [];
    const {atoms,active}=activeAtoms(page);
    const children=new Map<string,Atom[]>();
    for (const a of active) if(a.parent_id) {
      const items=children.get(a.parent_id)??[];
      items.push(a);
      children.set(a.parent_id,items);
    }
    return active.flatMap(atom=>{
      const kind=atom.kind as Kind;
      if(!kinds.includes(kind) || (kind==="block" && atom.attributes?.text_unit!==true))return [];
      const parent=atom.parent_id?atoms.get(atom.parent_id):undefined;
      if(kind==="line" && (parent?.kind==="caption"||parent?.kind==="cell") && parent.text===atom.text)return [];
      const caption=kind==="caption"?atom:parent?.kind==="caption"?parent:undefined;
      const figure=caption?.parent_id?atoms.get(caption.parent_id):undefined;
      const related=figure?.kind==="figure"?figure:undefined;
      const text=atom.text || (kind==="caption"?(children.get(atom.atom_id)??[]).filter(a=>a.kind==="line").map(a=>a.text).join(" "):"");
      if(kind==="line" && parent?.kind==="caption" && !parent.text)return [];
      const normalized=compact(text);
      if(!normalized.includes(query))return [];
      if(scope==="visual" && !visual.some(k=>k===kind))return [];
      if(scope==="charts" && (kind==="figure"?atom:related)?.attributes?.chart!==true)return [];
      if(scope==="price" && !price.test(normalized))return [];
      if(scope==="seals" && kind!=="stamp")return [];
      if(scope==="signing" && kind!=="signature" && kind!=="stamp" && !signing.test(normalized))return [];
      return [{atom,kind,text,related}];
    }).sort((a,b)=>(a.atom.reading_order??Infinity)-(b.atom.reading_order??Infinity));
  });
}
