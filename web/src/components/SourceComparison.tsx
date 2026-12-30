import { get } from "../api/client";
import { useI18n } from "../i18n";
import { href } from "../router";
import { ErrorBanner, Loading, useAsync } from "./common";
import { SourceImage } from "./ReviewSource";
import { resolveSource, selectionKey, type SourcePage, type SourceSelection } from "./sourceMatch";

function PinnedImage({selection}:{selection:SourceSelection}) {
  const {t}=useI18n();
  const {documentId,revision,hit}=selection;
  const path=`/api/v1/documents/${encodeURIComponent(documentId)}/pages/${hit.page}?revision=${revision}`;
  const request=useAsync(signal=>get<SourcePage>(path,signal).then(r=>r.data),[path]);
  if(request.error)return <ErrorBanner error={request.error} onRetry={request.reload}/>;
  if(!request.data || request.loading)return <Loading/>;
  const source=resolveSource(selection,request.data);
  if(!source)return <p className="banner warn" role="alert">{t("lookup.imageUnavailable")}</p>;
  const {page}=request.data;
  return <>
    <small className="meta">{t(`flow.${source.kind}`)} · {t(`flow.${source.localization}`)}</small>
    <SourceImage page={page} hit={{page_index:hit.page,atom_id:hit.atom_id,polygon:source.polygon}}/>
  </>;
}

export function SourceComparison({items,remove}:{items:SourceSelection[];remove:(key:string)=>void}) {
  const {t}=useI18n();
  return <section className="source-comparison" aria-label={t("lookup.compare")}>
    <strong>{t("lookup.compare")} · {items.length}/2</strong>
    <p className="meta">{t(items.length===1?"lookup.pickAnother":"lookup.compareHint")}</p>
    <div className="source-pair">
      {items.map(selection=>{
        const {jobId,revision,filename,hit}=selection;
        const key=selectionKey(selection);
        return <section key={key} className="source-card">
          <header>
            <a href={href({name:"workbench",jobId,source:{revision,page:hit.page,atom:hit.atom_id}})}>
              {filename} · {t("workbench.revision",{n:revision})} · {jobId.slice(-6)} · {t("lookup.page",{n:hit.page+1})} ↗
            </a>
            <button type="button" onClick={()=>remove(key)}>{t("lookup.unpin")}</button>
          </header>
          <p>{hit.before}<mark>{hit.match}</mark>{hit.after}</p>
          <PinnedImage selection={selection}/>
        </section>;
      })}
    </div>
  </section>;
}
