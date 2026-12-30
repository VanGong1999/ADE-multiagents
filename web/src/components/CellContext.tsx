import type {RevisionCompare, TableReview} from "../api/types";
import {useI18n} from "../i18n";

export function CellContext({review,comparison,engines,side,locate}:{
  review:TableReview;
  comparison:RevisionCompare;
  engines:[string[],string[]];
  side:"base"|"other";
  locate:(id:string)=>void;
}) {
  const {t}=useI18n();
  if(!review.context_count || !review.context_diffs?.length)return null;
  const position=(cell:{row:number;col:number})=>t("cross.contextPosition",{r:cell.row+1,c:cell.col+1});
  return <section className="cell-context">
    <h5>{t("cross.contextCount",{n:review.context_count})}</h5>
    <p className="meta">{t("cross.contextHint")}</p>
    <ol>
      {review.context_diffs.map(item=><li key={item[side].atom_id}>
        <button type="button" onClick={()=>locate(item[side].atom_id)}>
          {t("cross.contextNumber")} · {position(item)} · <bdi>{item[side].text}{item[side].trailing?"…":""}</bdi>
        </button>
        {!!item.header_path?.length&&<div className="cell-heading-path">
          <small>{t("cross.contextPath")}</small>
          {item.header_path.map((heading,i)=>{
            const value=heading[side];
            return <span key={`${heading.row}-${heading.col}`}>
              {i>0&&<span aria-hidden="true"> › </span>}
              {value?<button type="button" className="link" onClick={()=>locate(value.atom_id)}
                aria-label={t("cross.contextPath")+" · "+position(heading)+" · "+value.text}>
                <bdi>{value.text}{value.trailing?"…":""}</bdi>
              </button>:<em>{t("cross.contextMissing")}</em>}
            </span>;
          })}
        </div>}
        {item.sources.map(source=>{
          const target=source[side];
          const label=t(`cross.context.${source.kind}`)+" · "+position(source);
          return <section key={`${source.kind}-${source.row}-${source.col}`}>
            <strong>{label}</strong>
            {(["base","other"] as const).map((s,i)=>{
              const cell=source[s];
              return <p key={s}>
                <small>{engines[i]?.join(" + ")} · {t("workbench.revision",{n:comparison[s].revision})}</small>
                {cell?<bdi>{cell.start?"…":""}{cell.text}{cell.trailing?"…":""}</bdi>
                  :<em>{t("cross.contextMissing")}</em>}
              </p>;
            })}
            {target&&<button type="button" className="link" aria-label={t("cross.contextLocate")+" · "+label+" · "+position(item)} onClick={()=>locate(target.atom_id)}>
              {t("cross.contextLocate")} · {t(`cross.context.${source.kind}`)}
            </button>}
          </section>;
        })}
      </li>)}
    </ol>
    {review.context_count>review.context_diffs.length&&<p className="meta">
      {t("cross.contextLimit",{n:review.context_diffs.length})}
    </p>}
  </section>;
}
