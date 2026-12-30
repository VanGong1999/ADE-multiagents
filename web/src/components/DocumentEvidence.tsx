import {useMemo,useState} from "react";
import type {Atom,Page} from "../api/types";
import {useI18n} from "../i18n";
import {documentEvidence,type EvidenceScope} from "./evidenceIndex";
import "./documentEvidence.css";

export default function DocumentEvidence({pages,selected,jump}:{
  pages:Page[]; selected:string|null; jump:(a:Atom)=>void;
}){
  const {t}=useI18n();
  const [input,setInput]=useState("");
  const [scope,setScope]=useState<EvidenceScope>("all");
  const [offset,setOffset]=useState(0);
  const hits=useMemo(()=>documentEvidence(pages,scope,input),[pages,scope,input]);
  const size=12;
  const location=(atom:Atom)=>{
    const loc=atom.polygon?.length?atom.localization:null;
    return loc==="native" || loc==="aligned" || loc==="estimated"?loc:"unavailable";
  };
  return <section className="doc-evidence" aria-label={t("lookup.title")}>
    <label>{t("lookup.title")}
      <input type="search" placeholder={t("lookup.hint")} value={input} maxLength={128}
        onChange={e=>{setInput(e.target.value);setOffset(0);}}/>
    </label>
    <div className="toolbar">
      {(["all","visual","charts","price","signing","seals"] as const).map(k=><button type="button" key={k}
        aria-pressed={scope===k} onClick={()=>{setScope(k);setOffset(0);}}>{t(`lookup.${k}`)}</button>)}
    </div>
    {(scope!=="all" || input.trim()) && <>
      <p className="meta" role="status">{hits.length?t("lookup.count",{n:hits.length,p:new Set(hits.map(h=>h.atom.page_index)).size}):t("lookup.none")}</p>
      {scope!=="all" && <p className="meta">{t(scope==="charts"?"lookup.chartHint":scope==="seals"?"lookup.sealHint":scope==="signing"?"lookup.role":scope==="price"?"lookup.total":"lookup.visualHint")}</p>}
      <ol start={offset+1}>
        {hits.slice(offset,offset+size).map(({atom,kind,text,related})=><li key={atom.atom_id}>
          <button type="button" aria-pressed={selected===atom.atom_id} onClick={()=>jump(atom)}>
            <small>{t("lookup.page",{n:atom.page_index+1})} · {kind==="line"||kind==="block"||kind==="cell"?t(`flow.${kind}`):kind==="figure" && atom.attributes?.chart===true?t("lookup.chart"):t(`lookup.${kind}`)} · {t(`flow.${location(atom)}`)}</small>
            {kind==="stamp" && <small className="review-warn">{t(text?"lookup.sealReading":"lookup.sealEmpty")}</small>}
            {text && <span>{text}</span>}
          </button>
          {related && <button type="button" aria-pressed={selected===related.atom_id} onClick={()=>jump(related)}>{t("lookup.toFigure")} · {t(`flow.${location(related)}`)}</button>}
        </li>)}
      </ol>
      {hits.length>size && <div className="toolbar">
        <button disabled={!offset} onClick={()=>setOffset(offset-size)}>{t("flow.previous")}</button>
        {offset+1}–{Math.min(offset+size,hits.length)} / {hits.length}
        <button disabled={offset+size>=hits.length} onClick={()=>setOffset(offset+size)}>{t("flow.next")}</button>
      </div>}
    </>}
  </section>;
}
