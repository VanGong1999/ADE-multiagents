import {useState} from "react";
import {useI18n} from "../i18n";
import {previewRules, type RuleFile, type FilenameRule} from "./filenameRules";

type Selection = {template:string;term:string} | null;

export function FilenamePanel({rows, targets, busy, change}: {
  rows: RuleFile[];
  targets: Map<string,string>;
  busy:boolean;
  change:(choices:Map<string,Selection>)=>void;
}) {
  const {t} = useI18n();
  const [rules,setRules] = useState<FilenameRule[]>([{keywords:"",template:""}]);
  const preview = previewRules(rows,rules,targets);
  if (!targets.size || (!preview.candidates.length && !preview.applied.length)) return null;
  const edit = (i:number, patch:Partial<FilenameRule>) =>
    setRules(list=>list.map((rule,j)=>i===j ? {...rule,...patch} : rule));
  const examples = [
    {keywords:"合同,协议,contract",template:"purchase_contract"},
    {keywords:"发票,invoice",template:"vat_invoice"},
    {keywords:"收据,小票,receipt",template:"purchase_receipt"},
  ].filter(rule=>targets.has(rule.template));
  return <details className="filename-rules">
    <summary>{t("routing.title")}</summary>
    <p className="meta">{t("routing.hint")}</p>
    <fieldset disabled={busy}>
      {rules.map((rule,i)=><div key={i} className="filename-rule">
        <input aria-label={t("routing.words",{n:i+1})} placeholder={t("routing.example")}
          maxLength={200} value={rule.keywords} onChange={e=>edit(i,{keywords:e.target.value})}/>
        <span aria-hidden="true">→</span>
        <select aria-label={t("routing.target",{n:i+1})} value={rule.template}
          onChange={e=>edit(i,{template:e.target.value})}>
          <option value="">{t("routing.choose")}</option>
          {[...targets].map(([id,label])=><option key={id} value={id}>{label}</option>)}
        </select>
        <button type="button" aria-label={t("routing.remove",{n:i+1})}
          onClick={()=>setRules(list=>list.filter((_,j)=>j!==i))}>×</button>
      </div>)}
      <div className="filename-actions">
        <button type="button" disabled={rules.length>=20}
          onClick={()=>setRules(list=>[...list,{keywords:"",template:""}])}>{t("routing.add")}</button>
        {!!examples.length && (!rules.length || (rules.length===1 && !rules[0]?.keywords && !rules[0]?.template)) &&
          <button type="button" onClick={()=>setRules(examples)}>{t("routing.samples")}</button>}
      </div>
      {!!rules.length && (preview.incomplete ? <p className="meta">{t("routing.incomplete")}</p> :
        <ul>{preview.candidates.map(row=>{
          const hit = preview.suggestions.get(row.id);
          const conflict = preview.conflicts.get(row.id);
          return <li key={row.id}><bdi>{row.file.name}</bdi>
            {hit ? <strong>“{hit.term}” → {targets.get(hit.template)}</strong> :
              conflict ? <strong className="banner warn">{t("routing.conflict")} · {conflict.map(id=>targets.get(id)).join(" / ")}</strong> :
              <span className="meta">{t("routing.unchanged")}</span>}</li>;
        })}</ul>)}
      <div className="filename-actions">
        <button type="button" disabled={!preview.suggestions.size}
          onClick={()=>change(preview.suggestions)}>{t("routing.apply",{n:preview.suggestions.size})}</button>
        {!!preview.applied.length && <button type="button"
          onClick={()=>change(new Map(preview.applied.map(row=>[row.id,null])))}>
          {t("routing.undo",{n:preview.applied.length})}</button>}
      </div>
    </fieldset>
  </details>;
}
