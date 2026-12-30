import type { ContractKey, TraceNode } from "../api/types";
import { useI18n } from "../i18n";

type Coverage = NonNullable<TraceNode["quality_summary"]>["contract_coverage"];

export function ContractCoverage({ report, locate }: {
  report: Coverage;
  locate?: (path: ContractKey) => void;
}) {
  const {t} = useI18n();
  if (!report) return null;
  const paths = (["contract_no", "amount", "sign_date"] as const).filter(key => report[key]);
  if (!paths.length) return null;
  return <section className="contract-coverage" aria-label={t("ade.contract.title")}>
    <header><h4>{t("ade.contract.title")}</h4><small>{t("ade.contract.snapshot")}</small></header>
    <table>
      <thead><tr>
        {(["field", "proposed", "grounded", "normalized", "outcome"] as const).map(key =>
          <th key={key} scope="col">{t(`ade.contract.${key}`)}</th>)}
      </tr></thead>
      <tbody>{paths.map(path => {
        const row = report[path]!;
        const outcome = !row.proposed ? "missing" : !row.grounded ? "unsupported" :
          !row.normalized ? "unparsed" : !row.selected ? "held" : row.conflict ? "conflict" : "review";
        const name = t(`ade.contract.${path}`);
        return <tr key={path} data-path={path} data-outcome={outcome}>
          <th scope="row">{locate ? <button type="button" className="link" onClick={()=>locate(path)}
            aria-label={t("ade.contract.open", {name})}>{name} <span aria-hidden="true">↗</span></button> : name}</th>
          <td>{row.proposed}</td><td>{row.grounded}</td><td>{row.normalized}</td>
          <td><span>{t(`ade.contract.${outcome}`)}</span>
            {row.conflict && outcome!=="conflict" && <span>{t("ade.contract.conflict")}</span>}</td>
        </tr>;
      })}</tbody>
    </table>
    <small>{t("ade.contract.note")}</small>
  </section>;
}
