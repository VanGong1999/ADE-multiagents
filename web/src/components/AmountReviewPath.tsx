import type {Atom, Evidence, Field, JobResult} from "../api/types";
import {useI18n} from "../i18n";
import {reviewReason} from "../i18n/reviewReason";
import {Icon} from "./Icon";
import {SourceLines, amountComparison, sourceLocations} from "./SourceLines";

type Props = {
  field: Field;
  result: JobResult;
  atoms: ReadonlyMap<string, Atom>;
  page: number;
  active: string | null;
  span?: Evidence["text_span"];
  locate: (ev:Evidence)=>void;
  review: ()=>void;
};

export function AmountReviewPath({field, result, atoms, page, active, span, locate, review}: Props) {
  const {t}=useI18n();
  if(field.review || field.reasons.includes("REDACTED_BY_ACL") || field.unit!=="CNY" ||
     field.path!=="amount" || field.normalized!=null || !field.critical) return null;
  const pair=amountComparison(field,atoms,result);
  const formula=!pair && !field.cny_check && field.reasons.includes("AMOUNT_PRICING_FORMULA") &&
    !!field.evidence.length && sourceLocations(field,atoms,result)[0]?.ev===field.evidence[0];
  if (!pair && !formula && (field.evidence.length || field.cny_check)) return null;
  const reason = ["CNY_TAX_MISMATCH","CNY_WORDS_MISMATCH","CNY_WORDS_UNREADABLE","CNY_AGREEMENT_SCOPE",
    "AMOUNT_CLAUSE_CONTINUES","OCR_SOURCE_CONFLICT"].find(r=>field.reasons.includes(r));
  return <section className="amount-review-path" aria-label={t("fee.trace")}>
    <header><strong><Icon name="alert" size={15}/>{t("fee.trace")}</strong>
      <span>{pair ? t(`written.${pair.check.status}`) : t(formula?"fee.basis":"fee.unlocated")}</span>
    </header>
    {formula && <SourceLines field={field} atoms={atoms} identity={result} page={page}
      active={active} activeSpan={span} onLocate={locate}/>}
    {pair && <ol>
      {(["digits","words","tail"] as const).map(key=>{
        const source=pair[key];
        if (!source) return null;
        const {ev, raw}=source;
        const selected=active===ev.atom_id && !!span && !!ev.text_span &&
          span[0]===ev.text_span[0] && span[1]===ev.text_span[1];
        const available=ev.localization!=="unavailable" && !!ev.polygon?.length &&
          result.document.pages.some(p=>p.page_index===ev.page_index && p.render_artifact_id);
        return <li key={key}>
          <button type="button" disabled={!available} aria-pressed={selected} onClick={()=>locate(ev)}>
            <span>{t(`written.${key}`)}</span><bdi>{raw}</bdi>
            <small>{t("workbench.page",{n:ev.page_index+1})} {available && <Icon name="expand" size={12}/>}</small>
          </button>
          {selected && <p>{source.left}<mark>{raw}</mark>{source.right}</p>}
        </li>;
      })}
    </ol>}
    <footer>
      <p>{formula ? reviewReason("AMOUNT_PRICING_FORMULA",t) : !pair ? t("fee.find") : reason ? reviewReason(reason,t) : t("fee.hold")}</p>
      <button type="button" onClick={review}>{t("fee.open")} →</button>
    </footer>
  </section>;
}
