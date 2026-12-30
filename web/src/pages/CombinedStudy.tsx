import {useState} from "react";
import {useI18n} from "../i18n";
import raw from "../assets/eval/combined-study.json?raw";

const names=["contract_no","party_a","party_b","amount","sign_date","signer"] as const;
const operations={clean:"original",motion:"motion_blur",stamp:"stamp",tilt:"rotation"} as const;
type Group="aligned_holdout"|"development"|"confirmation"|"seal_regression"|"seal_confirmation"|"seal_holdout"|"line_holdout"|"line_confirmation";
type Grade="exact"|"miss"|"wrong_or_conflict"|"abstain";
type Row={chain:string;field:typeof names[number];before:Grade;after:Grade;review:boolean;blank?:boolean};
const study=JSON.parse(raw) as Record<Group,Row[]> & {
  word_checks: {cohort:"replay"|"fresh";field:string;correct:boolean;flag:boolean}[]
};

function counts(rows:Row[],verdict:Grade){
  const total=(key:"before"|"after")=>rows.filter(r=>r[key]===verdict).length;
  return `${total("before")} → ${total("after")}`;
}

export function CombinedStudy(){
  const {t}=useI18n();
  const [group,setGroup]=useState<Group>("aligned_holdout");
  const [filter,setFilter]=useState("all");
  const rows=study[group].filter(r=>filter==="all"||r.field===filter);
  const aligned=group==="aligned_holdout";
  const current=group.startsWith("line_");
  const comparison=group.startsWith("seal_");
  const blanks=rows.filter(r=>r.blank);
  const present=rows.length-blanks.length;
  const improved=rows.filter(r=>r.before!=="exact"&&r.after==="exact").length;
  const lost=rows.filter(r=>r.before==="exact"&&r.after!=="exact").length;
  const chains=[...new Set(rows.map(r=>r.chain))];
  const reviewed=(set:Row[])=>set.filter(r=>r.review).length;
  const cost=reviewed(rows);
  const nameErrors=rows.filter(r=>r.after==="wrong_or_conflict"&&["party_a","party_b","signer"].includes(r.field));
  const caught=reviewed(nameErrors);
  return <section className="combined-study">
    <div className="study-scope">
      <select aria-label={t("scanRecovery.group")} value={group} onChange={e=>setGroup(e.target.value as Group)}>
        <option value="aligned_holdout">{t("compound.aligned")}</option>
        <option value="line_holdout">{t("compound.lineHoldout")}</option>
        <option value="line_confirmation">{t("compound.lineDevelop")}</option>
        <option value="seal_holdout">{t("compound.sealTest")}</option>
        <option value="seal_confirmation">{t("compound.sealConfirm")}</option>
        <option value="seal_regression">{t("compound.sealRegression")}</option>
        <option value="confirmation">{t("compound.confirm")}</option>
        <option value="development">{t("compound.develop")}</option>
      </select>
      <select aria-label={t("compound.field")} value={filter} onChange={e=>setFilter(e.target.value)}>
        <option value="all">{t("compound.all")}</option>
        {names.map(n=><option key={n} value={n}>{t(`study.${n}`)}</option>)}
      </select>
      <strong>{aligned?"v4 → v5":current?"v3 → v4":comparison?"v2 → v3":"v1 → v2"}　{counts(rows,"exact")} / {present}</strong>
      <span>{t("compound.change",{n:improved,c:lost})}</span>
      {blanks.length>0&&<span>{t("compound.blanks")} {counts(blanks,"abstain")} / {blanks.length}</span>}
      <span>{t("compound.cost",{n:cost,c:caught})}</span>
      {nameErrors.length>caught&&<b className="study-unflagged">{t("compound.unflagged",{n:nameErrors.length-caught})}</b>}
    </div>
    <div className="paired-scroll"><table className="data num" aria-label={t("compound.title")}>
      <thead><tr><th>{t("compound.order")}</th><th>{t("compound.exact")}</th>
        <th>{t("aug.held")}</th><th>{t("aug.wrong")}</th><th>{t("compound.review")} · {aligned?"v5":current?"v4":comparison?"v3":"v2"}</th></tr></thead>
      <tbody>{[...chains,"all"].map(key=>{
        const lines=key==="all"?rows:rows.filter(r=>r.chain===key);
        const misses=lines.filter(r=>r.after==="miss").length;
        const wrong=lines.filter(r=>r.after==="wrong_or_conflict").length;
        return <tr key={key} data-total={key==="all"}>
          <th scope="row">{key==="all"?t("compound.total"):key.split("_").map(op=>
            op==="horizontal"||op==="vertical" ? t(`compound.${op}`) : t(`aug.${operations[op as keyof typeof operations]}`)).join(" → ")}</th>
          <td>{counts(lines,"exact")} / {lines.filter(r=>!r.blank).length}</td>
          <td data-missed={misses>0}>{counts(lines,"miss")}</td>
          <td data-error={wrong>0}>{counts(lines,"wrong_or_conflict")}</td>
          <td>{reviewed(lines)}</td>
        </tr>;
      })}</tbody>
    </table></div>
    <p>{t(aligned?"compound.alignedScope":current?"compound.lineScope":comparison?"compound.sealScope":"compound.scope")}</p>
    {group==="line_holdout" && ["all","party_a","party_b","signer"].includes(filter) &&
      <div className="word-study">
        <strong>{t("compound.wordTitle")}</strong>
        {(["replay","fresh"] as const).map(cohort=>{
          const set=study.word_checks.filter(row=>row.cohort===cohort&&(filter==="all"||filter===row.field));
          const errors=set.filter(row=>!row.correct);
          const flagged=errors.filter(row=>row.flag).length;
          return <div key={cohort}>
            <b>{t(cohort==="fresh"?"compound.fresh":"compound.replay")}</b>
            <span>{t("compound.detected",{n:flagged,c:errors.length})}</span>
            <span data-error={flagged<errors.length}>{t("compound.missed",{n:errors.length-flagged})}</span>
            <span>{t("compound.extra",{n:set.filter(r=>r.correct&&r.flag).length,c:set.length-errors.length})}</span>
          </div>;
        })}
      </div>}
  </section>;
}
