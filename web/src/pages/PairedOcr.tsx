import {samplePdf} from "./samplePdf";
import { useState } from "react";

import tilesRaw from "../../../docs/audit/evidence/phase-38/tiled.json?raw";
import ablationRaw from "../../../docs/audit/evidence/phase-38/ablation.json?raw";
import low from "../../../docs/audit/evidence/phase-38/paired.json?raw";
import high from "../../../docs/audit/evidence/phase-38/paired-300.json?raw";
import {useI18n} from "../i18n";
import {textScore} from "./textScore";

type Ratio=number|null;
type Metrics={precision:Ratio;recall:Ratio;f1:Ratio};
type Run={text:string;ms:number;cer:Ratio;wer:Ratio;numeric:Metrics;missing:string[];extra:string[];
  sub:number;delete:number;insert:number;discarded:number|null;
  table:{teds:number;structure:number;correct:number;truth_cells:number}|null;
  layout:{iou:Ratio;order:Ratio;tp:number;truth:number}|null};
const ids=["E01","E09"] as const;
type Engine=typeof ids[number];
type Report={dpi:number;versions:Record<Engine,string>;
  pages:{id:number;reference:string;size:number[];source:string;raster:string;runs:Record<Engine,Run>}[];
  summary:Record<Engine,{cer:Ratio;wer:Ratio;numeric:Metrics;p50:number;p95:number;p99:number;
    ok:number;attempts:number;timeouts:number;pages_s:number}>};
const originals=import.meta.glob<string>("../assets/eval/*.png",{eager:true,query:"?url",import:"default"});
const reports=[low,high].map(raw=>JSON.parse(raw) as Report);
const names={E01:"MinerU",E09:"Tesseract"};
const samples=["cases","fine","mixed","invoice","signed"] as const;
const percent=(v:Ratio)=>v==null?"—":(v*100).toFixed(2)+"%";

function Differences({missing,extra}:Pick<Run,"missing"|"extra">) {
  const {t}=useI18n();
  return <div className="ocr-diff">{!missing.length && !extra.length?<span>{t("ocr.match")}</span>:
    (["missing","extra"] as const).map(k=>{
      const values=k==="missing"?missing:extra;
      return values.length?<span data-kind={k} key={k}>{t(`ocr.${k}`)} <bdi>{values.join(" · ")}</bdi></span>:null;
    })}</div>;
}

type TilePage=Pick<Run,"cer"|"text"|"missing"|"extra"|"ms">&{
  regions:{box:[number,number,number,number];mode:"table"|"tile";status:"ok"|"skipped"|"failed"}[];
  candidates:{tile:number;text:string;box:[number,number,number,number]}[];
  calls:number;duplicates:number;uncertain:number;
};
const tiled=JSON.parse(tilesRaw) as {pages:TilePage[];summary:{cer:Ratio;numeric:Metrics};tile:number;overlap:number};
const maskTrial=JSON.parse(ablationRaw) as {summary:Record<"prior"|"projected",{hits:number;cells:number;teds:number;numeric:Metrics}>};
function TileDiagnostic({index}:{index:number}){
  const {t}=useI18n();
  const page=reports[1]!.pages[index]!;
  const trial=tiled.pages[index]!;
  const [active,setActive]=useState<number|null>(null);
  const region=active==null?null:trial.regions[active];
  const preview=region?trial.candidates.filter(c=>c.tile===active).map(c=>c.text).join("\n"):trial.text;
  const {prior,projected}=maskTrial.summary;
  return <details className="tile-study">
    <summary>{t("ocr.tileStudy")} · {tiled.tile} px · {t("ocr.overlap")} {tiled.overlap*100}%</summary>
    <p className="meta">{t("ocr.protocol")}</p>
    <div className="tile-body">
      <div className="tile-canvas">
        <img src={originals[`../assets/eval/p${page.id}-300.png`]} loading="lazy" alt={t(`ocr.${samples[index]!}`)}/>
        <svg viewBox={`0 0 ${page.size.join(" ")}`} aria-hidden="true">
          {trial.regions.map(({box:[x,y,r,b],mode,status},i)=>
            <rect key={i} x={x} y={y} width={r-x} height={b-y} data-mode={mode} data-state={status} data-active={active===i}/>)}
          {trial.candidates.map(({box:[x,y,r,b],tile},i)=>active===tile &&
            <rect key={i} x={x} y={y} width={r-x} height={b-y} className="tile-line"/>)}
        </svg>
      </div>
      <div>
        <h3>{t("ocr.crops")} {trial.calls} · {t("ocr.duplicates")} {trial.duplicates} · {t("ocr.uncertain")} {trial.uncertain}</h3>
        <div role="group" aria-label={t("ocr.regions")}>
          <button type="button" aria-pressed={active===null} onClick={()=>setActive(null)}>{t("ocr.merged")}</button>
          {trial.regions.map((r,i)=><button key={i} type="button" aria-pressed={active===i} disabled={r.status!=="ok"} onClick={()=>setActive(i)}>
            {r.mode==="table"?t("ocr.tables"):""} {i+1}</button>)}
        </div>
        {region?<p className="mono">[ {region.box.join(", ")} ] px</p>:
          <><p>CER {percent(trial.cer)} · {trial.ms} ms</p><Differences {...trial}/></>}
        <pre>{preview||"—"}</pre>
      </div>
    </div>
    <h3>{t("ocr.maskTrial")}</h3>
    <p>{t("ocr.cells")} {prior.hits}/{prior.cells} → {projected.hits}/{projected.cells} · {t("ocr.f1")} {percent(prior.numeric.f1)} → {percent(projected.numeric.f1)} · TEDS {percent(prior.teds)} → {percent(projected.teds)}</p>
  </details>;
}

function LocalScore(){
  const {t}=useI18n();
  const [ref,setRef]=useState("");
  const [hyp,setHyp]=useState("");
  const [result,setResult]=useState<ReturnType<typeof textScore>|null>(null);
  return <details className="score-local"><summary>{t("ocr.local")}</summary>
    <p className="meta">{t("ocr.localHelp")}</p>
    <div className="score-input">{(["ref","hyp"] as const).map(k=><label key={k}>{t(`ocr.${k}`)}
      <textarea rows={4} maxLength={2000} spellCheck={false} autoComplete="off" value={k==="ref"?ref:hyp}
        onChange={e=>{setResult(null);(k==="ref"?setRef:setHyp)(e.target.value);}}/></label>)}</div>
    <button className="primary" type="button" disabled={!ref.trim()} onClick={()=>setResult(textScore(ref,hyp))}>{t("ocr.score")}</button>{" "}
    <button type="button" onClick={()=>{setRef("");setHyp("");setResult(null);}}>{t("ocr.clear")}</button>
    <div aria-live="polite">{result && <><p className="num">CER {percent(result.cer)} · WER {percent(result.wer)}
      {" · "}{t("ocr.precision")} {percent(result.precision)} · {t("ocr.recall")} {percent(result.recall)}
      {" · "}{t("ocr.f1")} {percent(result.f1)}</p><Differences {...result}/></>}</div>
  </details>;
}

export function PairedOcr(){
  const {t}=useI18n();
  const [index,setIndex]=useState(1);
  const [selected,setSelected]=useState(0);
  const [zoom,setZoom]=useState(0);
  const report=reports[selected]!;
  const page=report.pages[index]!;
  const download=()=>{
    const url=URL.createObjectURL(new Blob([JSON.stringify(reports,null,2)],{type:"application/json"}));
    const link=document.createElement("a");
    link.download="synthetic-ocr-200-300.json"; link.href=url;link.click();
    setTimeout(()=>URL.revokeObjectURL(url),1000);
  };
  return <section className="panel paired-ocr" aria-labelledby="paired-heading">
    <header><div><h2 id="paired-heading">{t("ocr.title")}</h2><span className="meta">{t("ocr.subtitle")}</span></div>
      <button type="button" onClick={download}>{t("ocr.download")}</button>
    </header>
    <div className="paired-scroll"><table className="data num" aria-label={t("ocr.scope")}><thead><tr>
      <th>{t("ocr.engine")}</th><th>DPI</th><th>CER ↓</th><th>WER ↓</th><th>{t("ocr.precision")}</th>
      <th>{t("ocr.recall")}</th><th>{t("ocr.f1")}</th><th>{t("ocr.ratio")}</th><th>{t("ocr.timeout")}</th>
      <th>P50 / P95 / P99 (ms)</th><th>{t("ocr.speed")}</th></tr></thead>
      <tbody>{ids.flatMap(e=>reports.map((r,i)=>{
        const s=r.summary[e];
        return <tr key={e+r.dpi} data-selected={i===selected}>
          <th scope="row">{names[e]}</th><td>{r.dpi}</td><td><b>{percent(s.cer)}</b></td><td>{percent(s.wer)}</td>
          <td>{percent(s.numeric.precision)}</td><td>{percent(s.numeric.recall)}</td><td>{percent(s.numeric.f1)}</td>
          <td>{s.ok} / {s.attempts}</td><td>{s.timeouts}</td><td>{s.p50} / {s.p95} / {s.p99}</td><td>{s.pages_s.toFixed(2)}</td>
        </tr>;
      }))}</tbody></table></div>
    <div className="paired-controls">
      <label>{t("ocr.sample")} <select value={index} onChange={e=>setIndex(Number(e.target.value))}>
        {samples.map((k,i)=><option value={i} key={k}>0{i+1} · {t(`ocr.${k}`)}</option>)}
      </select></label>
      <div role="group" aria-label={t("ocr.current")}>{reports.map((r,i)=>
        <button type="button" key={r.dpi} aria-pressed={selected===i} onClick={()=>setSelected(i)}>{r.dpi} DPI</button>)}</div>
      <span className="meta num">{page.size.join(" × ")} px · SHA256 {page.raster.slice(0,10)}</span>
    </div>
    <details className="paired-image">
      <summary>{t("ocr.original")} · {report.dpi} DPI</summary>
      <div role="group" aria-label={t("ocr.original")}>
        {[0,1,2].map(z=><button type="button" key={z} aria-pressed={zoom===z} onClick={()=>setZoom(z)}>
          {z?z*100+"%":t("ocr.fit")}
        </button>)}
        <a download={`synthetic-${page.id}.pdf`} href={samplePdf(page.id)}>{t("ocr.pdf")}</a>
        <a download={`synthetic-${page.id}-${report.dpi}.png`} href={originals[`../assets/eval/p${page.id}-${report.dpi}.png`]}>{t("ocr.png")}</a>
      </div>
      <div className="raster-scroll" key={page.raster} tabIndex={0} role="region" aria-label={t("ocr.original")}>
        <img loading="lazy" alt={t(`ocr.${samples[index]!}`)} width={zoom?zoom*page.size[0]!:"100%"}
          src={originals[`../assets/eval/p${page.id}-${report.dpi}.png`]}/>
      </div>
    </details>
    <div className="ocr-columns" aria-live="polite">
      <article><h3>{t("ocr.truth")}</h3><pre>{page.reference}</pre>
        <small className="meta">PDF · SHA256 {page.source.slice(0,12)}</small></article>
      {ids.map(e=>{
        const run=page.runs[e], grid=run.table, layout=run.layout;
        return <article key={e}>
          <h3>{e==="E01"?"MinerU ":""}{report.versions[e]} <small>{run.ms} ms</small></h3>
          <pre>{run.text}</pre>
          <p className="num" title={t("ocr.edits")}>CER {percent(run.cer)} · {t("ocr.errors")} {run.sub} / {run.delete} / {run.insert}</p>
          <Differences {...run}/>
          {!!run.discarded && <small>{t("ocr.excluded")} × {run.discarded}</small>}
          {samples[index]==="invoice" && (grid?
            <p>{t("ocr.cells")} {grid.correct}/{grid.truth_cells} · TEDS {percent(grid.teds)} · {t("ocr.table")} {percent(grid.structure)}</p>:
            <p className="meta">{t("ocr.noGrid")}</p>)}
          {layout && <p>{t("ocr.lineMatch")} {layout.tp}/{layout.truth} · IoU {percent(layout.iou)} · {t("ocr.order")} {percent(layout.order)}</p>}
        </article>;
      })}
    </div>
    <TileDiagnostic key={index} index={index}/>
    <LocalScore/>
    <details><summary>{t("ocr.help")}</summary>
      {(["notes","notes2","notes3"] as const).map(k=><p key={k} className="meta">{t(`ocr.${k}`)}</p>)}
    </details>
  </section>;
}
