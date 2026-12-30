import {useState} from "react";
import type {Page} from "../api/types";
import {useI18n} from "../i18n";

export function OrientationDetails({page,pages,jump}:{page:Page;pages:Page[];jump:(index:number)=>void}) {
  const {t}=useI18n();
  const [expanded,setExpanded]=useState(false);
  const report=page.orientation;
  if(!report) return null;
  const pending=pages.filter(p=>p.orientation?.clockwise===null);
  const next=pending.find(p=>p.page_index>page.page_index)??pending[0];
  const peak=Math.max(1,...report.votes);
  return <>
    <button type="button" className="direction-trigger" data-warn={report.clockwise===null}
      aria-expanded={expanded} onClick={()=>setExpanded(!expanded)}>
      {report.clockwise===null ? t("direction.verify") : report.clockwise ?
        t("direction.corrected",{n:report.clockwise}) : t("direction.normal")}
      <span aria-hidden="true">{expanded?" ▴":" ▾"}</span>
    </button>
    {expanded && <section className="direction-report" aria-label={t("direction.title")}>
      <div className="direction-title">
        <strong>{t("direction.title")}</strong>
        <span>{t("direction.probe",{width:report.probe_width,height:report.probe_height})}</span>
        <span>{t("direction.bands",{n:report.bands})}</span>
        {next && (next.page_index!==page.page_index || pending.length>1) &&
          <button type="button" onClick={()=>jump(next.page_index)}>{t("direction.next",{n:pending.length})} →</button>}
      </div>
      <div className="direction-bars">
        {report.votes.map((count,i)=><div key={i} data-active={i*90===report.clockwise}>
          <span>{i*90}°</span>
          <div><i style={{width:(100*count/peak)+"%"}}/></div>
          <b>{count}</b>
        </div>)}
      </div>
      <p>{t(`direction.${report.reason}`)}</p>
    </section>}
  </>;
}
