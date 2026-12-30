import type {Atom, Evidence, Field, JobResult} from "../api/types";
import {useI18n} from "../i18n";
import {reviewReason} from "../i18n/reviewReason";
import {SourceLines, sourceLocations} from "./SourceLines";
import {Icon} from "./Icon";

export function identityIssue(field:Field) {
  if (field.review || field.reasons.includes("REDACTED_BY_ACL")) return null;
  if (field.path==="signer"){
    if (field.disposition==="needs_review" && field.evidence.length) return "signing";
    if (["missing","unsupported"].includes(field.disposition) && field.normalized==null && !field.evidence.length)
      return "unlocated";
    return null;
  }
  if (field.disposition!=="needs_review" || field.normalized!=null ||
      !field.evidence.length) return null;
  const checks=field.path==="sign_date" ? ["DATE_ISOLATED_HEADING","DATE_INVALID","DATE_UNPARSEABLE"] :
    field.path==="contract_no" ? ["IDENTIFIER_FORMAT"] : [];
  return checks.find(reason=>field.reasons.includes(reason)) ?? null;
}

export function IdentityReviewPath({field, result, atoms, active, span, page, locate, review}: {
  field:Field; result:JobResult; atoms:ReadonlyMap<string, Atom>; active:string|null;
  span?:Evidence["text_span"]; page:number; locate:(ev:Evidence)=>void; review:()=>void;
}) {
  const {t}=useI18n();
  const issue=identityIssue(field);
  if (!issue || result.split) return null;
  const rows=sourceLocations(field,atoms,result);
  const missing=issue==="unlocated";
  const signing=field.path==="signer";
  if (!missing && (!rows.length || rows[0]?.ev!==field.evidence[0])) return null;
  const date=field.path==="sign_date";
  const title=t(signing?"signer.title":date?"identity.date":"identity.code");
  return <section className="identity-path" aria-label={title}>
    <header><strong><Icon name="alert" size={15}/>{title}</strong>
      <span>{t(signing && !missing ? "signer.pending" : "identity.empty")}</span>
    </header>
    <p>{missing ? t("signer.find") : signing ? t(field.reasons.includes("FIELD_CONFLICT") ?
      "signer.conflict" : "reviewReason.CONTRACT_SIGNING_ROLE") : reviewReason(issue,t)}</p>
    {!missing && <SourceLines field={field} atoms={atoms} identity={result} page={page}
      active={active} activeSpan={span} onLocate={locate}/>}
    <footer><small>{t(missing?"signer.manual":"identity.guide")}</small>
      <button type="button" onClick={review}>{t(signing?"signer.review":date?"ade.openDates":"identity.reviewCode")} →</button>
    </footer>
  </section>;
}
