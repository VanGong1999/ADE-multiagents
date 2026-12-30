import {useState} from "react";
import {useI18n} from "../i18n";
import raw from "../assets/eval/augment12/results.json?raw";
import "../styles/augmentation.css";

const variations=["gaussian_blur","motion_blur","jpeg","rotation","perspective","gaussian_noise",
  "shadow","low_contrast","occlusion","downsampling","watermark","stamp"] as const;
type Variation=typeof variations[number];
type Grade="exact"|"held"|"unlocated"|"wrong"|"masked"|"unsafe"|"failed";
type Row={source:number;variant:Variation|"original";dpi:number;size:number[];params:Record<string,unknown>;
  fields:Record<"contract_no"|"amount",Grade>;preview:string};
const report=JSON.parse(raw) as {version:string;rows:Row[]};
const sources=[...new Set(report.rows.map(r=>r.source))];
const previews=import.meta.glob<string>("../assets/eval/augment12/*.png",{eager:true,query:"?url",import:"default"});
function scores(variant:Row["variant"]){
  const rows=report.rows.filter(r=>r.variant===variant);
  const grades=rows.flatMap(r=>Object.values(r.fields));
  const masked=variant==="occlusion"?rows.length:0;
  return {exact:grades.filter(g=>g==="exact").length,visible:grades.length-masked,
    abstain:grades.filter(g=>g==="masked").length,masked};
}

export function AugmentationStudy(){
  const {t}=useI18n();
  const [source,choose]=useState(sources[0]!);
  const [variant,select]=useState<Variation>("motion_blur");
  const [pixels,zoom]=useState(false);
  const current=report.rows.filter(r=>r.source===source);
  const base=current.find(r=>r.variant==="original")!;
  const selected=current.find(r=>r.variant===variant)!;
  const total=scores(variant);
  const clean=scores("original");
  return <section className="aug-study" aria-label={t("aug.title")}>
    <div className="study-scope">
      <strong>{t("aug.overview")}</strong>
      <span>CPU · E09 · {report.version} · {base.dpi} DPI</span>
    </div>
    <div className="aug-pair">
      <div className="aug-choices">
        <header><b>{t("aug.changes")}</b><small>{t("aug.score")}</small></header>
        {variations.map(v=>{
          const s=scores(v);
          return <button type="button" key={v} data-variation={v} aria-pressed={v===variant} onClick={()=>select(v)}>
            <span>{t(`aug.${v}`)}</span>
            <meter min={0} max={s.visible} value={s.exact} aria-label={t("aug.score")}/>
            <b>{s.exact} / {s.visible}</b>
          </button>;
        })}
      </div>
      <div className="aug-example">
        <div className="toolbar">
          <strong>{t(`aug.${variant}`)}</strong>
          <select aria-label={t("aug.selected")} value={source} onChange={e=>choose(Number(e.target.value))}>
            {sources.map((s,i)=><option key={s} value={s}>{t("study.source")} {i+1} · {s}</option>)}
          </select>
          <button type="button" onClick={()=>zoom(!pixels)}>{t(pixels?"study.fit":"study.pixel")}</button>
        </div>
        <div className="aug-summary">
          <span>{t("aug.summary")} <strong>{clean.exact}/{clean.visible} → {total.exact}/{total.visible}</strong></span>
          {total.masked>0&&<span>{t("aug.maskedCount")} <strong>{total.abstain}/{total.masked}</strong></span>}
        </div>
        {!pixels&&<small>{t("aug.pixels")}</small>}
        <div className="aug-crops" data-pixels={pixels}>
          {[base,selected].map(row=>{
            const url=previews[`../assets/eval/augment12/${row.preview}`];
            return <figure key={row.preview}>
              <figcaption><b>{t(`aug.${row.variant}`)}</b> · {row.size.join(" × ")} px · {row.dpi} DPI</figcaption>
              <div><img alt={t(`aug.${row.variant}`)+" · "+t("study.amount")} src={url}/></div>
            </figure>;
          })}
        </div>
        <table className="data" aria-label={t("aug.selected")}>
          <thead><tr><th>{t("study.source")}</th><th>{t("study.contract_no")}</th><th>{t("study.amount")}</th></tr></thead>
          <tbody>{[base,selected].map(row=><tr key={row.preview}>
            <th scope="row">{t(`aug.${row.variant}`)}</th>
            {(["contract_no","amount"] as const).map(k=><td key={k} data-grade={row.fields[k]}>{t(`aug.${row.fields[k]}`)}</td>)}
          </tr>)}</tbody>
        </table>
        <details><summary>{t("aug.detail")}</summary><code>{JSON.stringify(selected.params)}</code></details>
      </div>
    </div>
    <p>{t("aug.note")}</p>
  </section>;
}

type Values=Partial<Record<Grade,number>>;
type Metrics={before:Values;after:Values;gained:number;lost:number};
type ScanKind=Variation|"original"|"vertical";
type Cohort={total:Metrics;variants:Partial<Record<ScanKind,Metrics&{applied:number;samples:number}>>};
export type ScanStudy={development:Cohort;confirmation:Cohort};

function comparison(score:Metrics){
  const visible=(v:Values)=>Object.entries(v).reduce((n,[k,m])=>n+(["masked","unsafe"].includes(k)?0:m),0);
  return `${score.before.exact??0} → ${score.after.exact??0} / ${visible(score.before)}`;
}

export function RecoveryStudy({data}:{data:ScanStudy}){
  const {t}=useI18n();
  const [group,pick]=useState<keyof ScanStudy>("confirmation");
  const {total,variants}=data[group];
  const count=(v:Values,k:Grade)=>v[k]??0;
  const counts=(score:Metrics,k:Grade)=>`${count(score.before,k)} → ${count(score.after,k)}`;
  const order:ScanKind[]=["motion_blur","vertical","stamp","rotation","original",
    "gaussian_blur","jpeg","perspective","gaussian_noise","shadow","low_contrast","occlusion","downsampling","watermark"];
  return <section className="scan-study">
    <div className="study-scope">
      <label htmlFor="recovery-series">{t("scanRecovery.group")}</label>
      <select id="recovery-series" value={group} onChange={e=>pick(e.target.value as keyof ScanStudy)}>
        <option value="confirmation">{t("scanRecovery.confirmation")}</option>
        <option value="development">{t("scanRecovery.development")}</option>
      </select>
      <strong>{t("aug.score")}　{comparison(total)}</strong>
      <span>{t("scanRecovery.cost",{g:total.gained,l:total.lost})}</span>
    </div>
    <div className="paired-scroll"><table className="data num" aria-label={t("scanRecovery.study")}>
      <thead><tr><th>{t("aug.changes")}</th><th>{t("scanRecovery.pages")}</th><th>{t("aug.score")}</th>
        <th>{t("aug.held")}</th><th>{t("aug.wrong")}</th><th>{t("aug.maskedCount")}</th></tr></thead>
      <tbody>{order.map(k=>{
        const scores=variants[k];
        if(!scores)return null;
        const hidden=(scores.before.masked??0)+(scores.before.unsafe??0);
        return <tr key={k}>
          <th scope="row">{k==="motion_blur"?t("scanRecovery.h"):k==="vertical"?t("scanRecovery.v"):t(`aug.${k}`)}</th>
          <td>{scores.applied} / {scores.samples}</td>
          <td><b data-gain={scores.gained>0}>{comparison(scores)}</b></td>
          <td>{counts(scores,"held")}</td><td>{counts(scores,"wrong")}</td>
          <td>{hidden?`${counts(scores,"masked")} / ${hidden}`:"—"}</td>
        </tr>;
      })}</tbody>
    </table></div>
    <p>{t(group==="confirmation"?"scanRecovery.confirm":"scanRecovery.dev")}</p>
    <p>{t("scanRecovery.scope")}</p>
  </section>;
}
