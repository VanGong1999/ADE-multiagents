import {useI18n} from "../i18n";
import {blankRule,type BodyRule} from "./bodyRules";

export function BodyPanel({rules,setRules,targets,invalid,busy}:{
  rules:BodyRule[];setRules:(r:BodyRule[])=>void;targets:Map<string,string>;invalid:boolean;busy:boolean;
}){
  const {t}=useI18n();
  const edit=(i:number,patch:Partial<BodyRule>)=>setRules(rules.map((r,j)=>i===j?{...r,...patch}:r));
  return <section className="body-rules">
    <p className="meta">{t("body.hint")}</p>
    {rules.map((r,i)=><fieldset disabled={busy} key={i}>
      <legend>{t("body.rule",{n:i+1})}</legend>
      <label>{t("body.first")}<input value={r.first} maxLength={48} placeholder={t("body.firstHint")}
        onChange={e=>edit(i,{first:e.target.value})}/></label>
      <label>{t("body.second")}<input value={r.second} maxLength={48} placeholder={t("body.secondHint")}
        onChange={e=>edit(i,{second:e.target.value})}/></label>
      <label>{t("body.use")}<select value={r.target} onChange={e=>edit(i,{target:e.target.value})}>
        <option value="">{t("routing.choose")}</option>
        {[...targets].map(([id,label])=><option key={id} value={id}>{label}</option>)}
      </select></label>
      {rules.length>1 && <button type="button" onClick={()=>setRules(rules.filter((_,j)=>j!==i))}>{t("routing.remove",{n:i+1})}</button>}
    </fieldset>)}
    <button type="button" disabled={busy||rules.length>=6} onClick={()=>setRules([...rules,blankRule()])}>{t("routing.add")}</button>
    {invalid && <p role="status" className="meta">{t("body.invalid")}</p>}
  </section>;
}
