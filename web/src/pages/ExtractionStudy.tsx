import {CombinedStudy} from "./CombinedStudy";
import {AugmentationStudy,RecoveryStudy,type ScanStudy} from "./AugmentationStudy";
import {useState} from "react";
import {useTemplateName} from "../components/TemplateRoute";
import {useI18n} from "../i18n";
import counts from "../assets/eval/extraction-study.json?raw";

const fields=["contract_no","party_a","party_b","amount","sign_date","signer"] as const;
const templates=["purchase_receipt","purchase_contract","vat_invoice"] as const;
type Score={correct:number;total:number};
type Comparison={model:string;date:string;samples:number;injected:number;modes:Mode[]};
type Mode=Score & {method:"rules"|"DS-CHAT"|"rules+DS-CHAT";clean_matches:number;injected_matches:number;fields:Record<typeof fields[number],number>;requests:number;succeeded:number;tokens:number};
type Run=Score & {native:"auto"|"off";dpi:number;templates:Record<typeof templates[number],Score>;foreign:number};
type Result={template:boolean;matched:number;wrong:number};
type Sample={template:typeof templates[number];format:string;angle:number;turn:number|null;total:number;
  suggestions:number;confirmed:number;before:Result;after:Result};
type Series="replication"|"confirmation";
type RetryCounts={received:number;located:number;attempts:number;units:number};
type RetryMode="control"|"scoped_retry";
type RunCounts={contract_no:number;amount:number;words:number};
type Style="all"|"sans24"|"serif36"|"sans44";
type Control={id:number;style:Exclude<Style,"all">;conflict:boolean;grades:Record<"E01"|"E02"|"E09",("exact"|"wrong"|"missing")[]>};
type EngineStudyData={
  samples:Control[];
  groups:Record<Style,{samples:number;conflicts:number;scores:Record<"E01"|"E02"|"E09"|"dual",RunCounts>}>;
  glyphs:{confirmation:{samples:number;first:number;additional:number;abstain:number}};
  workflow:{samples:number;held:number};
};
const study=JSON.parse(counts) as Comparison & {recovery:ScanStudy;deskew:SkewStudyData;language:LanguageStudyData;engines:EngineStudyData;retries:Record<RetryMode,{groups:RetryCounts[];total:RetryCounts}>;standalone:Comparison;orientation:Record<Series,Sample[]>;amount_review:{checked:number;proposal_matches:number;automatic_accepts:number};runs:Run[]};
const ratio=({correct,total}:Score)=>`${correct} / ${total}`;

export function ExtractionStudy(){
  const {t,number}=useI18n();
  const label=useTemplateName();
  const [tab,show]=useState<"text"|"split"|"orientation"|"retry"|"language"|"engines"|"augment"|"recovery"|"combined">("text");
  const [kind,choose]=useState<typeof templates[number]|"all">("all");
  const [separate,setSeparate]=useState(false);
  const comparison=separate?study.standalone:study;
  const modeLabel=(mode:Mode)=>mode.method==="rules"?t("study.rules"):
    mode.method==="DS-CHAT"?t("study.modelOnly"):t("study.rules")+" + DeepSeek";
  return <section className="panel paired-ocr extraction-study" aria-label={t("study.title")}>
    <header>
      <div><h2>{t("study.title")}</h2><span className="meta">{t("study.scope")}</span></div>
      <div className="study-switch">
        <button type="button" aria-pressed={tab==="engines"} onClick={()=>show("engines")}>{t("study.engines")}</button>
        <button type="button" aria-pressed={tab==="augment"} onClick={()=>show("augment")}>{t("aug.title")}</button>
        <button type="button" aria-pressed={tab==="recovery"} onClick={()=>show("recovery")}>{t("scanRecovery.study")}</button>
        <button type="button" aria-pressed={tab==="combined"} onClick={()=>show("combined")}>{t("compound.title")}</button>
        <button type="button" aria-pressed={tab==="language"} onClick={()=>show("language")}>{t("study.language")}</button>
        <button type="button" aria-pressed={tab==="text"} onClick={()=>show("text")}>DeepSeek · {t("study.text")}</button>
        <button type="button" aria-pressed={tab==="split"} onClick={()=>show("split")}>OCR · {t("study.split")}</button>
        <button type="button" aria-pressed={tab==="orientation"} onClick={()=>show("orientation")}>{t("study.orientation")}</button>
        <button type="button" aria-pressed={tab==="retry"} onClick={()=>show("retry")}>{t("study.retry")}</button>
      </div>
      {tab==="combined"?<a download="combined-study.json" href={new URL("../assets/eval/combined-study.json",import.meta.url).href}>{t("ocr.download")}</a>:tab==="augment"?<a download="augment12.json" href={new URL("../assets/eval/augment12/results.json",import.meta.url).href}>{t("aug.save")}</a>:<a download="extraction-study.json" href={new URL("../assets/eval/extraction-study.json",import.meta.url).href}>{t("ocr.download")}</a>}
    </header>
    {tab==="combined"?<CombinedStudy/>:tab==="recovery"?<RecoveryStudy data={study.recovery}/>:tab==="augment"?<AugmentationStudy/>:tab==="language"?<LanguageStudy/>:tab==="engines"?<EngineStudy/>:tab==="retry"?<RetryStudy/>:tab==="orientation"?<OrientationStudy/>:tab==="text"?<div>
      <div className="study-scope">
        <strong>{comparison.model}</strong>
        <select aria-label={t("study.history")} value={separate?"standalone":"hybrid"}
          onChange={e=>setSeparate(e.target.value==="standalone")}>
          {[study,study.standalone].map((run,i)=><option key={run.date} value={i?"standalone":"hybrid"}>
            {run.date} UTC · {t("study.contracts",{n:run.samples})} · {t(i?"study.threeModes":"study.twoModes")}
          </option>)}
        </select>
        <span>{t("study.historical")}</span>
      </div>
      <div className="paired-scroll"><table className="data num" aria-label={t("study.text")}>
        <thead><tr><th>{t("receipt.mode")}</th><th>{t("study.matches")}</th>
          <th>{t("study.clean")}</th><th>{t("study.injected")}</th>
          <th>{t("study.remote")}</th><th>{t("study.tokens")}</th></tr></thead>
        <tbody>{comparison.modes.map(m=><tr key={m.method} data-selected={m.method==="DS-CHAT"}>
          <th scope="row">{modeLabel(m)}</th>
          <td><b>{ratio(m)}</b></td>
          <td>{m.clean_matches} / {(comparison.samples-comparison.injected)*fields.length}</td>
          <td>{m.injected_matches} / {comparison.injected*fields.length}</td>
          <td>{m.requests?`${m.succeeded} / ${m.requests}`:"—"}</td><td>{number(m.tokens)}</td>
        </tr>)}</tbody>
      </table></div>
      <p>{t(separate?"study.singleCaveat":"study.caveat")}</p>
      <details><summary>{t("study.fieldDetail")}</summary>
        <div className="paired-scroll"><table className="data num"><thead><tr>
          <th>{t("schema.name")}</th>{comparison.modes.map(m=><th key={m.method}>{modeLabel(m)}</th>)}
        </tr></thead><tbody>{fields.map(k=><tr key={k}>
          <th scope="row">{t(`study.${k}`)}</th>
          {comparison.modes.map(m=><td key={m.method}>{m.fields[k]} / {comparison.samples}</td>)}
        </tr>)}</tbody></table></div>
      </details>
    </div>:<div>
      <div className="study-scope">
        <strong>{t("study.pages")}</strong>
        <select aria-label={t("study.group")} value={kind} onChange={e=>choose(e.target.value as typeof kind)}>
          <option value="all">{t("split.all")}</option>{templates.map(k=><option value={k} key={k}>{label(k)}</option>)}
        </select>
      </div>
      <div className="paired-scroll"><table className="data num" aria-label={t("study.split")}><thead>
        <tr><th>{t("receipt.mode")}</th><th>{t("study.cited")}</th><th>{t("study.missed")}</th></tr>
      </thead><tbody>{study.runs.map(run=>{
        const target=kind==="all"?run:run.templates[kind];
        return <tr key={run.native+run.dpi}>
          <th scope="row">{run.native==="auto"?t("receipt.native"):`OCR · ${run.dpi} DPI`}</th>
          <td><meter min="0" max={target.total} value={target.correct} aria-label={t("study.cited")}/> {ratio(target)}</td>
          <td>{target.total-target.correct}</td>
        </tr>;
      })}</tbody></table></div>
      <p>{t("study.result")}</p>
      {(kind==="all" || kind==="purchase_contract") && <p className="meta">{t("study.held",{
        n:study.amount_review.checked, matched:study.amount_review.proposal_matches,
        accepted:study.amount_review.automatic_accepts,
      })}</p>}
    </div>}
  </section>;
}

function OrientationStudy(){
  const {t}=useI18n();
  const label=useTemplateName();
  const [series,setSeries]=useState<Series>("confirmation");
  const [kind,choose]=useState<typeof templates[number]|"all">("all");
  const data=study.orientation[series].filter(row=>kind==="all"||row.template===kind);
  const sum=(rows:Sample[],metric:(r:Sample)=>number)=>rows.reduce((n,r)=>n+metric(r),0);
  return <div className="orientation-study">
    <div className="study-scope">
      <strong>E09 · {t("study.visual")}</strong>
      <select aria-label={t("study.series")} value={series} onChange={e=>setSeries(e.target.value as Series)}>
        <option value="confirmation">{t("study.fresh")}</option>
        <option value="replication">{t("study.retested")}</option>
      </select>
      <select aria-label={t("study.group")} value={kind} onChange={e=>choose(e.target.value as typeof kind)}>
        <option value="all">{t("split.all")}</option>{templates.map(k=><option value={k} key={k}>{label(k)}</option>)}
      </select>
      <span>PDF · PNG · JPEG</span>
    </div>
    <div className="paired-scroll"><table className="data num" aria-label={t("study.orientation")}>
      <thead><tr><th>{t("study.source")}</th><th>{t("study.direction")}</th>
        <th>{t("study.routing")}</th><th>{t("study.cited")}</th><th>{t("study.wrong")}</th>
        <th>{t("study.advice")}</th></tr></thead>
      <tbody>{[true,false].map(rotated=>{
        const rows=data.filter(r=>(r.angle!==0)===rotated);
        const paired=(f:(r:Result)=>number,total:number)=>
          <>{sum(rows,r=>f(r.before))} → <b>{sum(rows,r=>f(r.after))} / {total}</b></>;
        const advice=sum(rows,r=>r.suggestions);
        return <tr key={String(rotated)}>
          <th scope="row">{t(rotated?"study.turned":"study.upright")}</th>
          <td>{sum(rows,r=>Number((r.angle+(r.turn??0))%360===0))} / {rows.length}</td>
          <td>{paired(r=>Number(r.template),rows.length)}</td>
          <td>{paired(r=>r.matched,sum(rows,r=>r.total))}</td>
          <td>{sum(rows,r=>r.after.wrong)}</td>
          <td>{advice?sum(rows,r=>r.confirmed)+" / "+advice:"—"}</td>
        </tr>;
      })}</tbody>
    </table></div>
    <p>{t("study.pairNote")}</p>
    <details><summary>{t("study.byPage")}</summary>
      <div className="paired-scroll"><table className="data num"><thead><tr>
        <th>{t("study.source")}</th><th>{t("study.degrees")}</th><th>{t("study.correction")}</th>
        <th>{t("study.matches")}</th><th>{t("study.twin")}</th>
      </tr></thead><tbody>{data.filter(r=>r.angle!==0).map(row=>{
        const twin=data.find(r=>r.angle===0&&r.template===row.template&&r.format===row.format)!;
        return <tr key={row.format+row.template}>
          <th scope="row">{row.format.toUpperCase()} · {label(row.template)}</th>
          <td>{row.angle}°</td><td>{row.turn===null?t("direction.verify"):row.turn+"°"}</td>
          <td>{row.before.matched} → {row.after.matched} / {row.total}</td>
          <td>{twin.turn===null?t("direction.verify"):twin.turn+"°"} · {twin.after.matched} / {twin.total}</td>
        </tr>;
      })}</tbody></table></div>
    </details>
    <SkewStudy/>
  </div>;
}

const faultGroups=[
  ["anyFault",[0,1,2,3,4,5,6,7]],["cleanRun",[0,1]],["outage",[2,3]],
  ["timeout",[4,5]],["malformed",[6]],["persistent",[7]]
] as const;

function RetryStudy(){
  const {t}=useI18n();
  const [group,select]=useState(0);
  const indices=(faultGroups[group]??faultGroups[0])[1];
  const total=indices.length*2;
  return <div>
    <div className="study-scope">
      <strong>Tesseract · E09</strong>
      <select aria-label={t("study.fault")} value={group} onChange={e=>select(Number(e.target.value))}>
        {faultGroups.map(([key],i)=><option key={key} value={i}>{t(`study.${key}`)}</option>)}
      </select>
      <span>{t("study.retrySpec")}</span>
    </div>
    <div className="paired-scroll"><table className="data num" aria-label={t("study.retry")}>
      <thead><tr><th>{t("study.retryMode")}</th><th>{t("study.received")}</th><th>{t("study.located")}</th>
        <th>{t("study.attempts")}</th><th>{t("study.units")}</th></tr></thead>
      <tbody>{(["control","scoped_retry"] as const).map(mode=>{
        const sum=(key:keyof RetryCounts)=>indices.reduce<number>((n,i)=>n+study.retries[mode].groups[i]![key],0);
        return <tr key={mode} data-selected={mode==="scoped_retry"}>
          <th scope="row">{t(mode==="control"?"study.noRetry":"retry.title")}</th>
          <td>{sum("received")} / {total}</td><td><b>{sum("located")} / {total}</b></td>
          <td>{sum("attempts")}</td><td>{sum("units")}</td>
        </tr>;
      })}</tbody>
    </table></div>
    <p>{t("study.retryScoring")} {t("study.retryCaveat")}</p>
  </div>;
}

function EngineStudy(){
  const {t}=useI18n();
  const [style,select]=useState<Style>("all");
  const {groups,workflow,glyphs:{confirmation:g}}=study.engines;
  const {samples,conflicts,scores}=groups[style];
  const engines={E01:"MinerU",E02:"GLM-OCR",E09:"Tesseract",dual:"MinerU + GLM-OCR · "+t("study.both")};
  return <div>
    <div className="study-scope">
      <strong>{t("study.same")}</strong>
      <select aria-label={t("study.style")} value={style} onChange={e=>select(e.target.value as Style)}>
        <option value="all">{t("study.allFonts")}</option>
        <option value="sans24">Noto Sans · 24 px</option>
        <option value="serif36">Noto Serif · 36 px</option>
        <option value="sans44">Noto Sans Medium · 44 px</option>
      </select>
      <span aria-live="polite">{t("study.cnyScope",{n:samples,k:conflicts})}</span>
    </div>
    <div className="paired-scroll"><table className="data num" aria-label={t("study.same")}>
      <thead><tr><th>OCR</th><th>{t("study.number")}</th><th>{t("study.numeric")}</th><th>{t("study.written")}</th><th>{t("study.combined")}</th></tr></thead>
      <tbody>{(["E01","E02","E09","dual"] as const).map(key=>{
        const r=scores[key], total=r.contract_no+r.amount+r.words;
        return <tr key={key} data-selected={key==="dual"}><th scope="row">{engines[key]}</th>
          <td>{r.contract_no} / {samples}</td><td>{r.amount} / {samples}</td><td>{r.words} / {samples}</td>
          <td><meter aria-label={engines[key]} value={total} max={samples*3}/><b>{total} / {samples*3}</b></td>
        </tr>;
      })}</tbody>
    </table></div>
    <p>{t("study.interpret")}</p>
    <ControlReader style={style}/>
    <div className="engine-notes">
      <p><strong>{t("study.flowHead")}</strong>{t("study.flowBody",{n:workflow.samples,k:workflow.held})}</p>
      <p><strong>{t("study.extraHead")}</strong>{t("study.extraBody",{n:g.samples,first:g.first,more:g.additional,skip:g.abstain})}</p>
    </div>
  </div>;
}

const images=import.meta.glob<string>("../assets/eval/cny/*.png",{eager:true,query:"?url",import:"default"});
const faceNames={sans24:"Noto Sans · 24 px",serif36:"Noto Serif · 36 px",sans44:"Noto Sans Medium · 44 px"};

function ControlReader({style}:{style:Style}){
  const {t}=useI18n();
  const [open,expand]=useState(false);
  const [actual,zoom]=useState(false);
  const [id,choose]=useState(36);
  const samples=study.engines.samples.filter(s=>style==="all"||style===s.style);
  const pos=Math.max(0,samples.findIndex(s=>s.id===id));
  const sample=samples[pos]!;
  const src=images[`../assets/eval/cny/control-${sample.id}.png`];
  const names={E01:"MinerU",E02:"GLM-OCR",E09:"Tesseract"};
  return <details className="control-reader" onToggle={e=>expand(e.currentTarget.open)}>
    <summary>{t("study.controls")}</summary>
    {open && <div className="control-body">
      <div className="control-photo" key={sample.id} tabIndex={0} data-actual={actual}>
        <img src={src} alt={t("study.control")+" "+(sample.id-35)}/>
      </div>
      <div className="control-results">
        <div className="control-actions">
          <button type="button" disabled={!pos} aria-label={t("study.preceding")} onClick={()=>choose(samples[pos-1]!.id)}>‹</button>
          <select value={sample.id} aria-label={t("study.control")} onChange={e=>choose(Number(e.target.value))}>
            {samples.map(s=><option key={s.id} value={s.id}>#{s.id-35} · {faceNames[s.style]}</option>)}
          </select>
          <button type="button" disabled={pos===samples.length-1} aria-label={t("study.following")} onClick={()=>choose(samples[pos+1]!.id)}>›</button>
        </div>
        <strong aria-live="polite" data-conflict={sample.conflict}>{t(sample.conflict?"study.controlConflict":"study.controlMatch")}</strong>
        <div className="paired-scroll"><table className="data" aria-label={t("study.controls")}>
          <thead><tr><th>OCR</th><th>{t("study.number")}</th><th>{t("study.numeric")}</th><th>{t("study.written")}</th></tr></thead>
          <tbody>{(["E01","E02","E09"] as const).map(e=><tr key={e}><th scope="row">{names[e]}</th>
            {sample.grades[e].map((result,i)=><td key={i} data-grade={result}>{t(result==="wrong"?"study.readWrong":`study.${result}`)}</td>)}</tr>)}</tbody>
        </table></div>
        <div className="control-actions">
          <button type="button" aria-pressed={actual} onClick={()=>zoom(!actual)}>{t(actual?"study.fit":"study.pixel")}</button>
          <a download={`synthetic-${sample.id-35}.png`} href={src}>{t("study.save")}</a>
        </div>
      </div>
    </div>}
  </details>;
}

type LanguageScores = {
  pages:number; language_match:number; exact:number; expected:number; clean_totals:number;
  clean:number; conflict_held:number; conflicts:number; auto_accepted:number; false_fills:number;
};
const subsets=["all","pdf","png","jpeg","eng","chi_sim"] as const;
type Subset=typeof subsets[number];
type Cohort="confirmation"|"development";
type LanguageStudyData=Record<Cohort,Record<Subset,Record<"chi_sim"|"auto",LanguageScores>>>;

function LanguageStudy(){
  const {t}=useI18n();
  const [series,choose]=useState<Cohort>("confirmation");
  const [subset,filter]=useState<Subset>("all");
  const group=study.language[series][subset];
  const fraction=(hits:number,total:number)=>total?hits+" / "+total:"—";
  return <div>
    <div className="study-scope">
      <strong>{t("study.receiptScan")}</strong>
      <select aria-label={t("study.languageBatch")} value={series} onChange={e=>choose(e.target.value as Cohort)}>
        <option value="confirmation">{t("study.confirmLanguage")}</option>
        <option value="development">{t("study.devLanguage")}</option>
      </select>
      <select aria-label={t("study.languageFilter")} value={subset} onChange={e=>filter(e.target.value as Subset)}>
        {subsets.map(k=><option key={k} value={k}>{k==="all"?t("split.all"):k==="eng"||k==="chi_sim"?t(`script.${k}`):k.toUpperCase()}</option>)}
      </select>
      <span aria-live="polite">{t("study.difference",{n:group.auto.pages,k:group.auto.exact-group.chi_sim.exact})}</span>
    </div>
    <div className="paired-scroll"><table className="data num" aria-label={t("study.language")}>
      <thead><tr><th>{t("receipt.mode")}</th><th>{t("study.langHit")}</th>
        <th>{t("study.cited")}</th><th>{t("study.cleanTotals")}</th>
        <th>{t("study.holds")}</th><th>{t("study.falseFill")}</th><th>{t("study.accepts")}</th>
      </tr></thead>
      <tbody>{(["chi_sim","auto"] as const).map(mode=>{
        const r=group[mode];
        return <tr key={mode} data-selected={mode==="auto"}>
          <th scope="row">{t(mode==="auto"?"study.perPage":"study.fixedLang")}</th>
          <td>{fraction(r.language_match,r.pages)}</td>
          <td><meter min="0" max={r.expected} value={r.exact} aria-label={t("study.cited")}/><b>{fraction(r.exact,r.expected)}</b></td>
          <td>{fraction(r.clean_totals,r.clean)}</td><td>{fraction(r.conflict_held,r.conflicts)}</td>
          <td>{r.false_fills}</td><td>{r.auto_accepted}</td>
        </tr>;
      })}</tbody>
    </table></div>
    <p>{t("study.languageScope")}</p>
  </div>;
}

type SkewCounts={pages:number;corrected:number;exact:number;total:number;held:number;wrong:number};
type SkewStudyData=Record<"all"|"png"|"jpeg"|"pdf",Record<"tilted"|"upright",Record<"baseline"|"deskew",SkewCounts>>>;

function SkewStudy(){
  const {t}=useI18n();
  const [format,setFormat]=useState<keyof SkewStudyData>("all");
  return <section className="skew-study" aria-label={t("scan.pairs")}>
    <div className="study-scope">
      <strong>{t("scan.pairs")}</strong>
      <select value={format} aria-label={t("scan.format")} onChange={e=>setFormat(e.target.value as keyof SkewStudyData)}>
        <option value="all">{t("scan.all")}</option>
        {["png","jpeg","pdf"].map(key=><option key={key} value={key}>{key.toUpperCase()}</option>)}
      </select>
      <span>E09 · 250 DPI · 1.5° – 8°</span>
    </div>
    <div className="paired-scroll"><table className="data num" aria-label={t("scan.pairs")}>
      <thead><tr><th>{t("study.source")}</th><th>{t("scan.changed")}</th><th>{t("study.cited")}</th>
        <th>{t("study.wrong")}</th><th>{t("scan.held")}</th></tr></thead>
      <tbody>{(["tilted","upright"] as const).map(k=>{
        const {baseline:a,deskew:b}=study.deskew[format][k];
        return <tr key={k}>
          <th scope="row">{t(k==="tilted"?"scan.tilted":"study.upright")}</th>
          <td>{b.corrected} / {b.pages}</td><td>{a.exact} → <b>{b.exact} / {b.total}</b></td>
          <td>{a.wrong} → {b.wrong}</td><td>{a.held} → {b.held}</td>
        </tr>;
      })}</tbody>
    </table></div>
    <p>{t("scan.scope")}</p>
  </section>;
}
