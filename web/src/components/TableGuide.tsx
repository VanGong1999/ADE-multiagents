import {get} from "../api/client";
import type {Atom} from "../api/types";
import {useI18n} from "../i18n";
import {useSession} from "../session";
import {useAsync} from "./common";
import type {tableIndex} from "./tableIndex";

type Grid=ReturnType<typeof tableIndex>[number];
type Guide={
  document_id:string;revision:number;redacted?:boolean;
  tables?:{table_id:string;page_index:number;header_rows:number;cols:number;rows:number;
    columns:Record<string,string[]>;units:Record<string,string>;problems:unknown[]}[];
  continuations?:{src:string;dst:string;linked:boolean;status:"confirmed"|"proposed"|"stale"|"rejected"|null;
    features:{repeated_header?:boolean;continuation_cue?:boolean};reasons:string[]}[];
};

export function useTableGuide(documentId:string,revision:number,enabled:boolean){
  const {can}=useSession();
  const allowed=enabled&&can("graph:read")&&can("evidence:sensitive");
  return useAsync(async signal=>{
    if(!allowed)return null;
    const {data}=await get<Guide>("/api/v1/documents/"+encodeURIComponent(documentId)+"/graph?projection=tables&revision="+revision,signal);
    return data.document_id===documentId&&data.revision===revision&&!data.redacted?data:null;
  },[documentId,revision,allowed]);
}

export function TableGuide({guide,tables,grid,onPick}:{
  guide:Guide;tables:Grid[];grid:Grid;onPick:(a:Atom)=>void;
}){
  const {t}=useI18n();
  const id=grid.table.atom_id;
  const model=guide.tables?.find(m=>m.table_id===id&&m.page_index===grid.page&&m.cols===grid.width&&m.rows===grid.height);
  if(!model)return null;
  const pairs=guide.continuations?.filter(p=>p.src===id||p.dst===id)??[];
  return <aside className="table-guide">
    {pairs.map(pair=>{
      const next=pair.src===id;
      const target=tables.find(tb=>tb.table.atom_id===(next?pair.dst:pair.src)&&tb.page===grid.page+(next?1:-1));
      if(!target)return null;
      const status=pair.status??"separate";
      return <div className="guide-link" key={target.sheet}>
        <button type="button" onClick={()=>onPick(target.table)}>
          {t(next?"grid.nextTable":"grid.prevTable",{n:target.page+1})} · {target.sheet}
        </button>
        <span>{t(`grid.link.${status}`)}</span>
        {pair.reasons.some(r=>r.startsWith("UNIT_CONFLICT:"))?<strong>{t("grid.unitConflict")}</strong>:
          pair.features.repeated_header&&<small>{t("grid.repeat")}</small>}
        {pair.features.continuation_cue&&<small>{t("grid.cue")}</small>}
      </div>;
    })}
    {model.problems.length||grid.table.attributes?.grid_agreement===false?
      <p className="banner warn">{t("grid.checkHeaders")}</p>:
      model.header_rows>0&&<details>
        <summary>{t("grid.headerMap",{n:model.header_rows})}</summary>
        <ol>{Array.from({length:grid.width},(_,col)=>{
          const labels=model.columns[col]??[];
          const unit=model.units[col];
          return <li key={col}>{labels.join(" / ")||"—"} {unit&&<b> · {unit}</b>}</li>;
        })}</ol>
      </details>}
  </aside>;
}
