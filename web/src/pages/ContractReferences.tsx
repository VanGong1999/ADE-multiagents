import {useEffect, useState} from "react";

import {artifactUrl, downloadUrl, get, post, qs, releaseBlob} from "../api/client";
import {Confirm, Empty, ErrorBanner, Loading, useAsync} from "../components/common";
import {useI18n} from "../i18n";
import {href} from "../router";
import {useSession} from "../session";
import {names, summarize, type Answer, type Entry, type Field, type Score, type Source} from "./referenceScore";

function Original({id, page, zoom, seen}: {id:string; page:number; zoom:number; seen:()=>void}) {
  const {t}=useI18n();
  const [attempt,retry]=useState(0);
  const [url,setUrl]=useState("");
  const [error,setError]=useState<unknown>();
  useEffect(()=>{
    const ctl=new AbortController();
    let blob="";
    setError(null);
    setUrl("");
    artifactUrl(id,ctl.signal).then(value=>{
      if (ctl.signal.aborted) return releaseBlob(value);
      blob=value;
      setUrl(value);
    }).catch(err=>{ if (!ctl.signal.aborted) setError(err); });
    return ()=>{ctl.abort(); if (blob) releaseBlob(blob);};
  },[id,attempt]);
  if (error) return <ErrorBanner error={error} onRetry={()=>retry(attempt+1)}/>;
  if (!url) return <Loading/>;
  return <img src={url} width={zoom+"%"} alt={t("ref.source",{n:page})}
    onLoad={seen} onError={()=>setError(new Error("IMAGE_LOAD"))}/>;
}

function Breakdown({score}: {score:Score}) {
  const {t}=useI18n();
  return <section className="reference-breakdown">
    <h2>{t("ref.score")}</h2>
    {names.map(name=>{
      const field=score.fields[name];
      return <div key={name}>
        <span>{t(`ref.${name}`)}</span>
        <strong data-result={field?.status}>{t(`ref.${field?.status??"unclear"}`)}</strong>
        {field?.status==="correct" && <small>{!field.strict && t("ref.normalizedOnly")+" · "}
          {t(field.page_match?"ref.pageMatch":"ref.pageMismatch")}</small>}
        {field?.conflict && <small>{t("ref.conflict")}</small>}
      </div>;
    })}
  </section>;
}

type Draft = Partial<Record<Field,Answer>>;
function valid(name:Field,answer?:Answer) {
  if (!answer) return false;
  if (answer.state!=="value") return true;
  const v=answer.value;
  if (!v.trim() || v.trim()!==v) return false;
  if (name==="amount") return /^(0|[1-9][0-9]{0,15})(\.[0-9]{1,2})?$/.test(v);
  if (name!=="sign_date") return true;
  const date=new Date(v+"T00:00:00Z");
  return /^\d{4}-\d\d-\d\d$/.test(v) && !v.startsWith("0000") && Number.isFinite(date.getTime()) &&
    date.toISOString().slice(0,10)===v;
}

type EditorProps = {onDone:()=>void; changed:()=>void};
function Editor({source,onDone,changed}:EditorProps & {source:Source}) {
  const {t}=useI18n();
  const [page,go]=useState(1);
  const [zoom,setZoom]=useState(100);
  const [seen,mark]=useState<number[]>([]);
  const [draft,setDraft]=useState<Draft>({});
  const [confirm,ask]=useState(false);
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState<unknown>();
  const {pages,action,conflicts}=source;
  const fields=names.filter(name=>action==="label" || !!conflicts[name]);
  const count=fields.filter(name=>valid(name,draft[name])).length;
  const unseen=pages.findIndex((_,i)=>!seen.includes(i+1));
  const pageList=pages.map((id,i)=><option key={id} value={i+1}>{t("template.page",{n:i+1})}</option>);
  function update(name:Field,answer?:Answer) {
    setDraft(current=>({...current,[name]:answer}));
    changed();
  }
  async function save() {
    setBusy(true);
    setError(null);
    try {
      await post("/api/v1/documents/"+source.id+"/reference",{
        action,revision_sha256:source.revision_sha256,inspected:seen,answers:draft
      });
      onDone();
    } catch(err) { setError(err); setBusy(false); }
  }
  return <>
    <section className="reference-reader">
      <header>
        <button aria-label={t("ref.prev")} disabled={page===1} onClick={()=>go(page-1)}>‹</button>
        <select value={page} aria-label={t("ref.sourcePage")} onChange={e=>go(Number(e.target.value))}>{pageList}</select>
        <button aria-label={t("ref.next")} disabled={page===pages.length} onClick={()=>go(page+1)}>›</button>
        <small>{t("ref.seen",{n:seen.length,total:pages.length})}</small>
        <input type="range" min={65} max={250} step={5} value={zoom} aria-label={t("ref.zoom")}
          onChange={e=>setZoom(Number(e.target.value))}/>
        <button onClick={()=>setZoom(100)}>{zoom}%</button>
      </header>
      <div className="reference-sheet" key={page}>
        <Original id={pages[page-1]!} page={page} zoom={zoom}
          seen={()=>mark(list=>list.includes(page)?list:[...list,page])}/>
      </div>
    </section>
    <aside className="reference-entry">
      {source.score ? <Breakdown score={source.score}/> : !action ?
        <><h2>{t(`ref.${source.state}`)}</h2>{source.submitted && <b>{t("ref.submitted")}</b>}<p>{t("ref.locked")}</p></> :
        <form autoComplete="off" onSubmit={e=>{e.preventDefault();ask(true);}}>
          <h2>{t(`ref.${action}`)} <small>{count} / {fields.length}</small></h2>
          <p className="meta">{t(action==="resolve"?"ref.decide":"ref.instructions")}</p>
          <fieldset disabled={busy}>
            {fields.map(name=>{
              const answer=draft[name];
              const label=t(`ref.${name}`);
              return <div key={name} className="reference-field">
                <label>{label}
                  <select value={answer?.state??""} name={name} onChange={e=>{
                    const state=e.target.value;
                    update(name,state==="value"?{state,value:"",page}:
                      state==="absent" || state==="unclear"?{state}:undefined);
                  }}>
                    <option value="">{t("ref.choose")}</option>
                    {(["value","absent","unclear"] as const).map(k=><option key={k} value={k}>{t(`ref.${k}`)}</option>)}
                  </select>
                </label>
                {conflicts[name]?.map((a,i)=><button type="button" className="reference-choice" key={i}
                  onClick={()=>{update(name,a); if(a.state==="value") go(a.page);}}>
                  <b>{i+1}</b>{a.state==="value"?a.value+" · "+t("template.page",{n:a.page}):t(`ref.${a.state}`)}
                </button>)}
                {answer?.state==="value" && <div>
                  <input maxLength={300} value={answer.value} aria-label={label} spellCheck={false}
                    aria-invalid={!!answer.value && !valid(name,answer)}
                    placeholder={name==="sign_date"?"YYYY-MM-DD":name==="amount"?"0.00":t("ref.input")}
                    onChange={e=>update(name,{...answer,value:e.target.value})}/>
                  <select value={answer.page} aria-label={label+" · "+t("ref.sourcePage")}
                    onChange={e=>{const n=Number(e.target.value); go(n); update(name,{...answer,page:n});}}>
                    {pageList}
                  </select>
                </div>}
              </div>;
            })}
          </fieldset>
          {fields.some(k=>(k==="amount"||k==="sign_date") && draft[k]?.state==="value" && !valid(k,draft[k])) &&
            <p className="meta">{t("ref.format")}</p>}
          {error!=null && <ErrorBanner error={error}/>}
          <footer>{unseen>=0 && <button type="button" onClick={()=>go(unseen+1)}>{t("ref.inspect",{n:unseen+1})}</button>}
          <button className="primary" disabled={busy || count!==fields.length || seen.length!==pages.length}>
            {t("ref.save")}</button></footer>
          <Confirm open={confirm} message={t("ref.confirm")} onClose={()=>ask(false)} onConfirm={()=>void save()}/>
        </form>}
    </aside>
  </>;
}

function Detail({id,...props}:EditorProps & {id:string}) {
  const detail=useAsync(async signal=>(await get<Source>("/api/v1/documents/"+id+"/reference",signal)).data,[id]);
  if (detail.error) return <ErrorBanner error={detail.error} onRetry={detail.reload}/>;
  return detail.data?<Editor source={detail.data} {...props}/>:<Loading/>;
}

function Metrics({entries}: {entries:Entry[]}) {
  const {t}=useI18n();
  const s=summarize(entries);
  const ratio=(n:number,d:number)=>d?n+" / "+d:"—";
  const metrics={scope:entries.length,done:s.done,disputed:s.disputed,normalized:ratio(s.correct,s.truth),
    grounded:ratio(s.grounded,s.correct),unsupported:s.unsupported,matched:ratio(s.matched,s.documents),wrong:s.wrong,
    missing:s.missing,inserted:s.inserted,unscored:s.unscored};
  return <div className="reference-metrics num">
    {(Object.keys(metrics) as (keyof typeof metrics)[]).map(key=><span key={key}>
      {t(`ref.${key}`)}<b>{metrics[key]}</b></span>)}
  </div>;
}

export default function ContractReferences({batchId}:{batchId:string}) {
  const {t}=useI18n();
  const {can}=useSession();
  const [history,setHistory]=useState([""]);
  const [selected,select]=useState("");
  const [dirty,setDirty]=useState(false);
  const [confirm,ask]=useState(false);
  const [error,setError]=useState<unknown>();
  const [busy,setBusy]=useState(false);
  const base="/api/v1/batches/"+batchId+"/references";
  const query=qs({after:history.at(-1)});
  const list=useAsync(async signal=>(await get<{items:Entry[];next:string|null}>(base+query,signal)).data,[base,query]);
  const rows=list.data?.items??[];
  const current=rows.find(r=>r.id===selected)??rows.find(r=>r.action)??rows[0];
  const next=list.data?.next;
  const ready=!list.loading && !list.error;
  const exportable=ready && !!rows.length && rows.every(r=>r.score) && rows.some(r=>r.score!.unscored<names.length);
  const leave=()=>!dirty || window.confirm(t("ref.discard"));
  useEffect(()=>{
    if (!dirty) return;
    const guard=(event:BeforeUnloadEvent)=>event.preventDefault();
    window.addEventListener("beforeunload",guard);
    return ()=>window.removeEventListener("beforeunload",guard);
  },[dirty]);
  function move(cursors:string[]) {
    if (!leave()) return;
    setError(null); setDirty(false); select(""); setHistory(cursors);
  }
  async function download() {
    setBusy(true);
    setError(null);
    try {
      const {url}=await downloadUrl(base+"/export"+query,"POST",{body:rows.map(r=>r.id)});
      const a=document.createElement("a");
      a.href=url;
      a.download="contract-labels-"+batchId.slice(-8)+"-"+history.length+".json";
      a.click();
      window.setTimeout(()=>releaseBlob(url),1000);
    } catch(err) { setError(err); }
    finally { setBusy(false); }
  }
  return <div className="references">
    <div className="page-heading">
      <div><h1>{t("ref.title")} <small className="mono">/ {batchId.slice(-8)}</small></h1><p>{t("ref.hint")}</p></div>
      <a className="button" href={href({name:"jobs",batchId})} onClick={e=>{if(!leave()) e.preventDefault();}}>{t("groups.open")}</a>
    </div>
    <div className="panel">
      <div className="reference-controls">
        <button disabled={history.length<2 || !ready} onClick={()=>move(history.slice(0,-1))}>{t("read.prev")}</button>
        <b>{history.length}</b>
        <button disabled={!next || !ready} onClick={()=>next && move([...history,next])}>{t("read.next")}</button>
        <button onClick={()=>{if(leave()) {setDirty(false);setError(null);list.reload();}}} disabled={list.loading}>{t("review.refresh")}</button>
        {can("reviews:assign") && can("exports:create") &&
          <button className="primary" disabled={busy || !exportable} onClick={()=>ask(true)}>{t("ref.export")}</button>}
      </div>
      {error!=null && <ErrorBanner error={error}/>}
      {list.error!=null && <ErrorBanner error={list.error} onRetry={list.reload}/>}
      {list.loading && <Loading/>}
      {ready && (!current ? <Empty/> : <>
        <Metrics entries={rows}/>
        <div className="reference-workspace">
          <nav aria-label={t("ref.scope")}>
            {rows.map(row=><button key={row.id} aria-current={row.id===current.id}
              onClick={()=>{if (row.id!==current.id && leave()) { setDirty(false);select(row.id); }}}>
              <strong>{row.filename}</strong>
              <small data-stage={row.state}>{t(`ref.${row.state}`)}</small>
              {row.submitted && <small> · {t("ref.submitted")}</small>}
              {row.copies>1 && <small> · {t("ref.copies",{n:row.copies})}</small>}
            </button>)}
          </nav>
          {current.state==="unavailable"?<Empty>{t("ref.unavailable")}</Empty>:
            <Detail id={current.id} key={current.id} changed={()=>setDirty(true)}
              onDone={()=>{setDirty(false);select(current.id);list.reload();}}/>}
        </div>
      </>)}
    </div>
    <Confirm open={confirm} message={t("ref.privacy")} onClose={()=>ask(false)} onConfirm={()=>void download()}/>
  </div>;
}
