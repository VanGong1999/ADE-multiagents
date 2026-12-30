import {ModelTrial} from "../components/ModelTrial";
import {BodyPanel} from "./BodyPanel";
import {blankRule,validBodyRules} from "./bodyRules";
import {FilenamePanel} from "./FilenamePanel";
import {fileStamp,matchFiles,validReceipts,readDraft,saveDraft,type UploadDraft,type Receipts} from "./uploadResume";
import {BatchReread} from "../components/BatchReread";
import { useEffect, useRef, useState } from "react";

import { ApiError, get, hasToken, newKey, post } from "../api/client";
import type { Engine, JobSummary, SchemaRow } from "../api/types";
import { checkpoint, readCheckpoint, resolveUploads, sendUpload, writeCheckpoint } from "../components/uploadCheckpoint";
import { LocalRouting, localPair } from "../components/LocalRouting";
import { UploadResume } from "../components/UploadResume";
import { useTemplateName } from "../components/TemplateRoute";
import { recoverable, recoverJobs, recoveryKey, recoveryIssue } from "../components/recoverJobs";
import { BatchRecovery, recoveryReason } from "../components/BatchRecovery";
import { ModelSetup } from "../components/ModelSetup";
import { BatchFields } from "../components/BatchFields";
import { BatchSteps } from "../components/BatchSteps";
import { BatchProgress, BatchReviewLinks, StopGuidance } from "../components/BatchProgress";
import { BatchDownload } from "../components/BatchDownload";
import { useSession } from "../session";
import { Icon } from "../components/Icon";
import { terminalJobStatuses, useBatchJobs } from "../components/useBatchJobs";
import { ErrorBanner, Status, useAsync } from "../components/common";
import { hasKey, useI18n } from "../i18n";
import { capabilities, defaultLayer, filePlan, localChoices, type TextLayer } from "./uploadEngine";
import { acceptedFiles, isOffice, officeFiles, checkFile, refusedFile, duplicateFiles, matchingPlans, nameCollisions, type FileIssue } from "./uploadCheck";
import { waitForUploadSlot } from "./serialUpload";
import { href } from "../router";

const MODES = ["balanced", "fast", "accurate", "audit"] as const;
type Mode = (typeof MODES)[number];

const isPaged = (file: Pick<File,"name">) => /\.pdf$/i.test(file.name) || isOffice(file.name);
interface QueuedFile {
  issue?:FileIssue|null;
  previous?: Pick<JobSummary, "job_id" | "status">[];
  recoveredUpload?:boolean;
  recoveryKey?: string;
  registry?: string;
  batchKey: string;
  batchId?: string;
  documentId?: string;
  textLayer?: TextLayer;
  submittedLayer?: TextLayer;
  engineChoice?: string;
  dpiChoice?: string;
  submittedEngine?: string;
  submittedDpi?:string;
  id: string;
  file: File | Pick<File,"name"|"size">;
  stamp?:string;
  state: "waiting" | "sending" | "submitted" | "failed";
  job: string | null;
  error: unknown;
  key: string;
  options: string | null;
  schemaChoice: string | null;
  filenameMatch?: string;
  appliedSchema: string | null;
  languageChoice: string | null;
  submittedLanguage: string | null;
}

export default function Upload({ onQueueChange, visible }: { onQueueChange: (value: boolean) => void; visible: boolean }) {
  const { t, number } = useI18n();
  const [textLayer, setTextLayer] = useState<TextLayer>();
  const [languages, setLanguages] = useState("auto");
  const [mode, setMode] = useState<Mode>("balanced");
  const [resolution,setResolution] = useState("auto");
  const [pairDpi,setPairDpi] = useState("200");
  const [skipRepair,setSkipRepair]=useState(false);
  const [recovery,setRecovery]=useState(false);
  const [parallelPages,setParallelPages]=useState(false);
  const [deskew,setDeskew]=useState(false);
  const [orientation,setOrientation]=useState(false);
  const [pairChoice,setPairChoice]=useState<string[]|null>(null);
  const [engineChoice, setEngine] = useState<string | null>(null);
  const [bodyRules,setBodyRules]=useState([blankRule()]);
  const [schema, setSchema] = useState("");
  const [queue, setQueue] = useState<QueuedFile[]>([]);
  const [staged,setStaged]=useState(new Map<string,File>());
  const [comparison, setComparison] = useState<{
    files: File[]; matches: Map<number, number> | null;
  }>({files: [], matches: new Map()});
  const unsubmitted = queue.filter(row => !row.job).length + staged.size;
  useEffect(() => {
    if (!unsubmitted) return;
    const warn = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = true;
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [unsubmitted]);
  const valid = queue.filter((row):row is QueuedFile & {file:File} => row.issue===null && row.file instanceof File);
  const compared = valid.length === comparison.files.length &&
    valid.every((row, index) => row.file === comparison.files[index]);
  const comparing = !compared && valid.length > 1;
  useEffect(() => {
    if (queue.length < 2 && comparison.files.length) {
      setComparison({files: [], matches: new Map()});
      return;
    }
    if (!comparing || queue.some(row => row.issue === undefined)) return;
    const abort = new AbortController();
    const files = valid.map(row => row.file);
    void duplicateFiles(files, abort.signal).then(matches => {
      if (!abort.signal.aborted) setComparison({files, matches});
    }).catch(() => {
      if (!abort.signal.aborted) setComparison({files, matches: null});
    });
    return () => abort.abort();
  }, [queue, comparing, comparison.files.length]);
  const batch = useBatchJobs(queue, visible);
  const { can,me } = useSession();
  const [original,setOriginal] = useState(() => me && can("jobs:read") ? readCheckpoint(me) : null);
  const [exact,setExact] = useState(false);
  const [unavailable,setUnavailable] = useState(false);
  useEffect(() => onQueueChange(queue.length > 0 || staged.size > 0 || !!original), [queue.length, staged.size, original, onQueueChange]);
  useEffect(()=>{
    if (!me || original) return;
    const current=readCheckpoint(me);
    if (!current) return;
    const slots = current.slots.filter(s => queue.some(r => r.key === s.key));
    if(slots.length!==current.slots.length && !writeCheckpoint(me, slots.length ? {...current,slots} : null)) setUnavailable(true);
  },[me,original,queue]);
  const [resume,setResume]=useState(()=>readDraft(me));
  const [receipts,setReceipts]=useState<Receipts|null>(null);
  const [resumeError,setResumeError]=useState<"verify"|"files"|"settings"|null>(null);
  const [saved,setSaved]=useState<boolean|null>(null);
  const [preparing,setPreparing]=useState(false);
  const stamps=useRef(new WeakMap<File,string>());
  useEffect(()=>{
    if(!me||saved!==true||resume)return;
    const draft=readDraft(me);
    if(!draft){setSaved(null);return;}
    const items=draft.items.filter(item=>queue.some(row=>row.key===item.key));
    if(!queue.some(row=>!row.job&&row.issue===null)){
      saveDraft(me,null);
      setSaved(null);
    }else if(items.length && items.length!==draft.items.length){
      saveDraft(me,{...draft,items});
    }
  },[me,queue,saved,resume]);
  const canExport = can("exports:create") && can("evidence:sensitive");
  const [excluded, setExcluded] = useState<string[]>([]);
  // Another view can start a new run while the upload queue is hidden.
  useEffect(()=>{
    if (!batch.current) return;
    const latest = new Map(Object.values(batch.jobs).map(job=>[job.document_id,job.job_id]));
    const changed = new Map<string,string>();
    for (const row of queue) {
      const id = row.documentId && latest.get(row.documentId);
      if (row.job && id && id !== row.job) changed.set(row.job,id);
    }
    if (!changed.size) return;
    setQueue(rows=>rows.map(row=>{
      const id = row.job && changed.get(row.job);
      return id ? {...row,job:id,error:null,recoveredUpload:false,recoveryKey:undefined} : row;
    }));
    setExcluded(old=>old.map(id=>changed.get(id) ?? id));
  },[batch.jobs,batch.current,queue]);
  const ready = queue.flatMap(row => row.job && batch.jobs[row.job]?.result_revision ? [row.job] : []);
  const selected = ready.filter(id => !excluded.includes(id));
  const [tooMany, setTooMany] = useState(false);
  const [sampleError,setSampleError]=useState(false);
  const [serial, setSerial] = useState(false);
  const [waitingFor, setWaitingFor] = useState("");
  const [paused, setPaused] = useState(false);
  const [busy, setBusy] = useState(false);
  const [recovering, setRecovering] = useState(false);
  const stopRecovery = useRef(false);
  const [drag, setDrag] = useState(false);
  const alive = useRef(true);
  const sending = useRef(false);
  const controller = useRef<AbortController | null>(null);
  useEffect(() => {
    alive.current = true;
    return () => { alive.current = false; controller.current?.abort(); };
  }, []);
  const engines = useAsync((s) => get<{ engines: Engine[]; office_conversion?:boolean }>("/api/v1/engines", s).then(r=>r.data), []);
  const available = (engines.data?.engines ?? []).filter(e=>e.enabled_in_profile && e.dispatchable && e.provider_loaded);
  const office = engines.data?.office_conversion === true;
  const fileTypes = office ? acceptedFiles + "," + officeFiles : acceptedFiles;
  const local = localChoices(available);
  const custom=local.filter(e=>e.kind==="local_http");
  const duo=pairChoice??[custom[0]?.id??"",local.find(e=>e.id!==custom[0]?.id && e.id!=="E01")?.id??local.find(e=>e.id!==custom[0]?.id)?.id??""];
  const hasBothModels = ["E01","E04"].every(id=>local.some(e=>e.id===id));
  const localDefault=localPair(available.filter(e=>e.kind!=="fixture"));
  const engine=engineChoice??(localDefault?"dynamic":"");
  const {cpuMobile, canOrient, compareReaders, dynamicReaders, scopedMobile, mobileGlm, glmScope, pinnedDpi, real, hasPair, scopedGlm, priceBands, pinnedPdf, basic, rasterOnly, canReread, mobile, cpuOnly, scanOptions}
    = capabilities(available, engine);
  const dateBands = !!glmScope?.date_bands;
  const regionMode = glmScope?.mixed_pages?"ocr.mixedScope":dateBands ? (priceBands?"ocr.bothBands":"ocr.dateBands") : priceBands?"ocr.priceBands":null;
  const offerPairs=queue.some(row=>/\.pdf$/i.test(row.file.name) && !row.job && capabilities(available,row.engineChoice??engine).selected?.page_parallelism===2);
  const planFor = (row: QueuedFile) => filePlan(available, {
    engine, duo, mode, language: languages, template: schema, textLayer,
    resolution: isOffice(row.file.name) && resolution==="adaptive" ? "200" : resolution,
    pairDpi, deskew, recovery, orientation, skipRepair, parallelPages:parallelPages && /\.pdf$/i.test(row.file.name),
  }, {...row, pdf: isPaged(row.file)});
  const collisions = nameCollisions(valid.map(row=>row.file.name),compared?comparison.matches:null);
  const nameHints = new Map<string,string>();
  collisions.forEach(({position,total,different},index)=>{
    const label=t("fileCheck.sameName",{position,total});
    nameHints.set(valid[index]!.id,different?label+" · "+t("fileCheck.different"):label);
  });
  const duplicates = new Map<string, {name:string; position?:string}>();
  const removable = new Set<string>();
  const cleanable = !engines.loading && queue.every(row=>row.state==="waiting" && !row.stamp);
  if (compared && comparison.matches?.size) {
    const redundant = cleanable ? matchingPlans(comparison.matches,valid.map(row=>{
      const plan=planFor(row);
      return plan.invalid ? null : JSON.stringify([
        plan.selection,plan.options,row.engineChoice,row.schemaChoice,row.languageChoice,row.dpiChoice,row.textLayer,
      ]);
    })) : new Map<number,number>();
    comparison.matches.forEach((first,copy)=>{
      const id=valid[copy]!.id;
      const source=redundant.get(copy)??first;
      const label=collisions.get(source);
      duplicates.set(id,{name:valid[source]!.file.name,
        position:label?t("fileCheck.sameName",{position:label.position,total:label.total}):undefined});
      if (redundant.has(copy)) removable.add(id);
    });
  }
  const showPreprocessing = scanOptions || queue.some(r=>!r.job && planFor(r).scanOptions);
  const showOrientation=canOrient || queue.some(r=>!r.job && planFor(r).canOrient);
  const scanPreset = schema==="auto" && orientation && (deskew || recovery);
  const dpiText=(dpi:string)=>dpi==="adaptive"?t("ocr.adaptive"):dpi+" DPI";
  const templates = useAsync((s) => get<{ templates: { name: string }[] }>("/api/v1/schemas/templates", s).then((r) => r.data.templates), []);
  const published = useAsync((s) => get<{ schemas: SchemaRow[] }>("/api/v1/schemas", s).then(r => r.data.schemas.filter(row => row.status === "published")), []);
  const templateName = useTemplateName();
  const batchTemplate = schema==="body" ? t("body.title") : schema === "auto" ? t("template.auto") : !schema ? t("upload.schemaNone") :
    published.data?.find(row=>"registry:"+row.id===schema)?.name ?? templateName(schema);
  const batchEngine = available.find(e=>engine ? e.id===engine : e.default)?.name;
  const layerLabels: Record<TextLayer, string> = {
    profile: t("upload.textProfile"), auto: t("upload.textAuto"), verify: t("upload.textVerify"), off: t("upload.textOff"),
  };
  const layerOptions = Object.entries(layerLabels).map(([value,label]) =>
    <option key={value} value={value}>{label}</option>);
  const languageLabels: Record<string, string> = {
    auto: t("upload.autoLanguage"),
    "chi_sim+eng": t("upload.bilingual"),
    chi_sim: t("upload.chinese"),
    eng: "English",
  };
  const languageOptions = Object.entries(languageLabels).map(([value, label]) =>
    <option key={value} value={value}>{label}</option>);
  const routingTargets = new Map<string,string>();
  for (const tpl of templates.data ?? []) routingTargets.set(tpl.name,templateName(tpl.name));
  for (const row of published.data ?? []) routingTargets.set("registry:"+row.id,row.name+" · v"+row.version);
  const bodyInvalid = schema==="body" && (!validBodyRules(bodyRules)||bodyRules.some(r=>!routingTargets.has(r.target)));
  const schemaOptions = <>
    <option value="">{t("upload.schemaNone")}</option>
    <option value="auto">{t("template.auto")}</option>
    <optgroup label={t("schema.templates")}>{(templates.data ?? []).map(tpl => <option key={tpl.name} value={tpl.name}>{templateName(tpl.name)}</option>)}</optgroup>
    {published.data?.length ? <optgroup label={t("upload.published")}>{published.data.map(row => <option key={row.id} value={`registry:${row.id}`}>{row.name} · v{row.version}</option>)}</optgroup> : null}
  </>;
  const inspect = (id:string, file:File) => {
    void checkFile(file,office).then(issue => {
      if (alive.current) setQueue(rows=>rows.map(r=>r.id===id && r.file===file ? {...r,issue} : r));
    });
  };
  const replaceableJob = (job?:JobSummary|null) => job?.status==="failed" &&
    job.result_revision==null && hasKey(`inputError.${job.error_code?.split(":",1)[0]}`);
  const replaceRejected = (row:QueuedFile, file?:File) => {
    if (!file || sending.current || !can("jobs:create")) return;
    const job = row.job ? batch.jobs[row.job] : undefined;
    if (row.job ? !replaceableJob(job) : !row.issue) return;
    // A replacement is a new document. Keep the batch and explicit file settings,
    // but never reuse the old stamp, receipt, rerun request or document identity.
    const replacement:QueuedFile = {
      id:row.id, batchKey:row.batchKey, batchId:row.batchId, key:newKey("web-upload"),
      file, state:"waiting", job:null, error:null, options:null, appliedSchema:null, submittedLanguage:null,
      engineChoice:row.engineChoice, languageChoice:row.languageChoice,
      schemaChoice:row.filenameMatch ? null : row.schemaChoice,
      textLayer:isPaged(file)?row.textLayer:undefined, dpiChoice:isPaged(file)?row.dpiChoice:undefined,
      previous:job ? [...(row.previous??[]),{job_id:job.job_id,status:job.status}] : row.previous,
    };
    setQueue(rows=>rows.map(r=>r.id===row.id && r.key===row.key && r.job===row.job ? replacement : r));
    if (job) setExcluded(ids=>ids.filter(id=>id!==job.job_id));
    inspect(row.id,file);
  };
  const choose = (files: File[], sampleLanguages:string[]=[]) => {
    if (sending.current || resume) return;
    if (files.length + queue.length > 20) { setTooMany(true); return; }
    setTooMany(false);
    if(!queue.length)stamps.current=new WeakMap();
    const freshKey = newKey("upload-group");
    const added = files.map((file,i):QueuedFile=>({
      batchKey:queue[0]?.batchKey ?? freshKey, id:newKey("queue"), file, state:"waiting", job:null,
      error:null, key:newKey("web-upload"), options:null, schemaChoice:null, appliedSchema:null,
      languageChoice:sampleLanguages[i]??null, submittedLanguage:null
    }));
    setQueue(rows=>[...rows,...added]);
    added.forEach((row,i)=>inspect(row.id,files[i]!));
  };
  const loadSamples = async (receipt=false) => {
    if (sending.current || queue.length) return;
    const abort = new AbortController();
    controller.current = abort;
    sending.current = true;
    setSampleError(false);
    setBusy(true);
    try {
      const {benchmarkFiles,receipts} = await import("./samplePdf");
      const files = await benchmarkFiles(abort.signal,receipt);
      if (alive.current && !abort.signal.aborted) {
        sending.current = false;
        if(receipt) {
          setSchema("purchase_receipt");
          setResolution("250");
          setTextLayer("off");
        }
        choose(files,receipt?receipts.map(r=>r.variant.english?"eng":"chi_sim"):[]);
      }
    } catch {
      if (alive.current) setSampleError(true);
    } finally {
      sending.current = false;
      if (alive.current) setBusy(false);
    }
  };
  const update = (id: string, delta: Partial<QueuedFile>) => { if (alive.current) setQueue((rows) => rows.map((r) => r.id === id ? { ...r, ...delta } : r)); };
  const restore=async(files:File[]=[])=>{
    if(!resume||!me||sending.current)return;
    const ctl=new AbortController();
    controller.current=ctl;
    sending.current=true;
    setBusy(true);
    setResumeError(null);
    try{
      if(readDraft(me)?.batch!==resume.batch)throw Error("expired");
      const {data}=await post<Receipts>("/api/v1/uploads/receipts",
        {batch_key:resume.batch,keys:resume.items.map(i=>i.key)},{signal:ctl.signal});
      if(ctl.signal.aborted)return;
      if(!validReceipts(resume,data,receipts)){
        throw Error("unavailable receipt");
      }
      setReceipts(data);
      if(resume.items.some((item,i)=>!item.confirmed&&data.items[i])){
        // Keep confirmations across another refresh without persisting names, IDs or files.
        const verified={...resume,items:resume.items.map((item,i)=>({...item,confirmed:!!data.items[i]}))};
        setResume(verified);
        setSaved(saveDraft(me,verified));
      }
      const kept=new Map(staged);
      resume.items.forEach((item,i)=>{if(data.items[i])kept.delete(item.key);});
      setStaged(kept);
      const pending=resume.items.filter((_,i)=>!data.items[i]);
      if(!files.length&&kept.size<pending.length)return;
      const settings=resume.settings;
      const names=new Set(["","auto",...(templates.data??[]).map(v=>v.name),
        ...(published.data??[]).map(v=>"registry:"+v.id)]);
      if(pending.length&&((settings.schema==="body" ? !settings.bodyRules?.every(r=>routingTargets.has(r.target)) :
        !names.has(settings.schema))||pending.some(i=>
        (i.schemaChoice!==null&&!names.has(i.schemaChoice))||
        (i.engineChoice&&!local.some(e=>e.id===i.engineChoice)))||
        settings.duo?.some(id=>!local.some(e=>e.id===id))||
        (!["","pair","multi","dynamic","duo","mobile-glm"].includes(settings.engine)&&!available.some(e=>e.id===settings.engine))||
        (settings.engine==="mobile-glm"&&!scopedMobile)||(settings.engine==="pair"&&!hasPair)||(["multi","dynamic"].includes(settings.engine)&&real.length<2))){
        setResumeError("settings");
        return;
      }
      const matches=pending.length ? await matchFiles(resume,data,files,ctl.signal,kept).catch(()=>null) : kept;
      if(ctl.signal.aborted)return;
      if(!matches){setResumeError("files");return;}
      if(matches.size<pending.length){
        setStaged(matches);
        return;
      }
      const restored=resume.items.map((item,index):QueuedFile=>{
        const known=data.items[index];
        const file=known?{name:known.filename,size:known.size}:matches.get(item.key)!;
        if(file instanceof File)stamps.current.set(file,item.stamp);
        return {id:newKey("queue"),batchKey:resume.batch,key:item.key,file,stamp:item.stamp,
          documentId:known?.document_id,batchId:known?data.batch_id:undefined,job:known?.job_id??null,
          state:known?"submitted":"waiting",issue:null,error:null,options:null,
          schemaChoice:item.schemaChoice,languageChoice:item.languageChoice,dpiChoice:item.dpiChoice,
          engineChoice:item.engineChoice,textLayer:item.textLayer,submittedLanguage:null,appliedSchema:null};
      });
      if(pending.length){
        setParallelPages(settings.parallelPages??false);setMode(settings.mode);setEngine(settings.engine);setPairChoice(settings.duo);
        setLanguages(settings.languages);setSchema(settings.schema);if(settings.bodyRules)setBodyRules(settings.bodyRules);setResolution(settings.resolution);
        setPairDpi(settings.pairDpi);setTextLayer(settings.textLayer);setSerial(settings.serial);
        setOrientation(settings.orientation);setRecovery(settings.recovery);setSkipRepair(settings.skipRepair??false);setDeskew(settings.deskew);
      }
      setStaged(new Map());setQueue(restored);setSaved(true);setResume(null);setReceipts(null);
    }catch{if(!ctl.signal.aborted)setResumeError("verify");}
    finally{sending.current=false;if(alive.current)setBusy(false);}
  };

  const prepare = (row:QueuedFile) => {
    const {basic: localMinerU, selection, submittedLanguage, submittedLayer, submittedDpi, submittedEngine,
      options, invalid} = planFor(row);
    if (invalid) return null;
    let appliedSchema = selection;
    if (selection.startsWith("registry:")) {
      const version = published.data?.find(v => `registry:${v.id}` === selection);
      if (!version) return null;
      options.schema = { name: version.name, version: version.version };
      appliedSchema = `${version.name} · v${version.version}`;
    } else if (selection==="body"){
      options.body_rules=bodyRules.map(r=>{
        const version=published.data?.find(v=>"registry:"+v.id===r.target);
        return {terms:[r.first,r.second],schema:version?{name:version.name,version:version.version}:{template:r.target}};
      });
      appliedSchema=t("body.title");
    } else if (selection==="auto") options.auto_template=true;
    else if (selection) options.schema = { template: selection };
    const serialized = JSON.stringify(options);
    const registry=selection.startsWith("registry:") ? selection.slice(9) : undefined;
    return {localMinerU, appliedSchema, submittedEngine, submittedLanguage, submittedLayer, submittedDpi, serialized, registry};
  };
  // A checkpoint replays the exact multipart options. Serial queues, body rules and
  // model trials use editable drafts so restore can revalidate their dependencies.
  const supportsExact = !serial && !skipRepair && schema!=="body" && !queue.some(row=>{
    const plan=planFor(row);
    return !!row.stamp || !(row.file instanceof File) || plan.basic || plan.selection==="body" ||
      (plan.options.engines as string[]|undefined)?.some(id=>id.startsWith("X_"));
  });
  const useExact = supportsExact && (exact || queue.length===1);

  const submit = async (files: QueuedFile[]) => {
    if (sending.current || engines.loading || bodyInvalid) return;
    if (comparing || !files.length || files.some(r=>r.issue===undefined)) return;
    sending.current = true;
    setBusy(true);

    const ctl = new AbortController();
    controller.current = ctl;
    setPaused(false);
    const prior = serial ? queue.flatMap(row => row.job ? [{id:row.job, name:row.file.name}] : []) : [];
    try {
      let draft:UploadDraft|null=null;
      const eligible=queue.filter(r=>r.issue===null);
      if(me && can("jobs:read") && eligible.length){
        if (useExact) {
          setSaved(null);
          saveDraft(me,null);
          try {
            const plans = eligible.map(row=>{
              const plan = row.options && (row.job || !files.includes(row))
                ? {serialized:row.options,registry:row.registry} : prepare(row);
              if(!plan || !(row.file instanceof File)) throw Error("settings");
              return {...plan,file:row.file,key:row.key};
            });
            const next = await checkpoint(eligible[0]!.batchKey,plans,ctl.signal);
            if (ctl.signal.aborted || !alive.current || !hasToken()) return;
            setUnavailable(!writeCheckpoint(me,next));
          } catch {
            if(ctl.signal.aborted || !alive.current)return;
            setUnavailable(true);
          }
        } else {
          setUnavailable(!writeCheckpoint(me,null));
          setPreparing(true);
          try{
            const batch=eligible[0]!.batchKey;
            const items:UploadDraft["items"]=[];
            for(const row of eligible){
              let stamp=row.stamp;
              if(row.file instanceof File){
                stamp=stamps.current.get(row.file)??await fileStamp(row.file,batch,ctl.signal);
                stamps.current.set(row.file,stamp);
              }
              if(!stamp)throw Error("no stamp");
              items.push({key:row.key,stamp,confirmed:!!row.job,languageChoice:row.languageChoice,
                schemaChoice:row.schemaChoice,engineChoice:row.engineChoice,dpiChoice:row.dpiChoice,textLayer:row.textLayer});
            }
            if(ctl.signal.aborted||!alive.current)return;
            draft={created:Date.now(),batch,items,settings:{schema,...(schema==="body"?{bodyRules}:{}),languages,mode,resolution,pairDpi,deskew,
              orientation,recovery,skipRepair,parallelPages,engine,duo:engine==="duo"?duo:null,serial,textLayer}};
            setSaved(saveDraft(me,draft));
          }catch{
            if(ctl.signal.aborted)return;
            setSaved(false);
          }finally{if(alive.current)setPreparing(false);}
        }
      }
      for (const row of files) {
        if (!alive.current || ctl.signal.aborted || !hasToken()) break;
        if (row.state === "submitted" || row.issue!==null || !(row.file instanceof File)) continue;
        if (prior.length) {
          try {
            for (const previous of prior) {
              setWaitingFor(previous.name);
              if (!await waitForUploadSlot(previous.id, ctl.signal)) {
                if (alive.current) setPaused(true);
                return;
              }
            }
            prior.length = 0;
          } catch {
            if (alive.current) setPaused(true);
            return;
          } finally {
            if (alive.current) setWaitingFor("");
          }
        }
        if (ctl.signal.aborted || !hasToken()) return;
        const confirm = (data:{job_id:string; batch_id?:string; document_id:string}, recoveredUpload=false) => {
          const hint=draft?.items.find(i=>i.key===row.key);
          if(me&&draft&&hint){
            hint.confirmed=true;
            if(draft.items.every(i=>i.confirmed)){
              saveDraft(me,null);
              setSaved(null);
            }else setSaved(saveDraft(me,draft));
          }
          if (serial) prior.push({id:data.job_id, name:row.file.name});
          update(row.id,{state:"submitted",job:data.job_id,batchId:data.batch_id,
            documentId:data.document_id,error:null,recoveredUpload});
        };
        // A transport failure can occur after commit. Resolve it before applying
        // any new settings, including a different template or a memory-heavy model.
        if(row.error==="removed") continue;
        if((row.options!==null || row.stamp) && can("jobs:read")){
          try{
            const {data}=await post<Receipts>("/api/v1/uploads/receipts",
              {batch_key:row.batchKey,keys:[row.key]},{signal:ctl.signal});
            if(ctl.signal.aborted||!alive.current)return;
            const found=data.items[0];
            if(data.items.length!==1 || !data.batch_id || (found!==null &&
                (!found?.job_id || !found.document_id || found.size!==row.file.size)))throw Error("receipt");
            if(found){
              confirm({...found,batch_id:data.batch_id},true);
              continue;
            }
            // A missing file receipt can also mean deletion. Resolve the slot
            // immediately before sending, including after a draft was restored.
            const slot=await resolveUploads(row.batchKey,[row],ctl.signal);
            if(ctl.signal.aborted || !alive.current || !hasToken())return;
            if(slot.batch_id!==data.batch_id)throw Error("receipt");
            if(slot.removed.includes(0)){
              update(row.id,{state:"failed",error:"removed"});
              continue;
            }
            const late=slot.received.find(entry=>entry.index===0);
            if(late){
              confirm({...late,batch_id:slot.batch_id},true);
              continue;
            }
          }catch{
            if(!ctl.signal.aborted)update(row.id,{state:"failed",error:"checkReceipt"});
            break;
          }
        }
        const plan=prepare(row);
        if (!plan) {
          update(row.id, {state:"failed", error:planFor(row).invalid ? "ENGINE_NOT_IN_PROFILE" : "unavailableSchema"});
          continue;
        }
        const {localMinerU, appliedSchema, submittedEngine, submittedLanguage, submittedLayer, submittedDpi, serialized, registry} = plan;
        // Recheck after any serial wait. A lost response must still be replayable
        // under its original key even if memory availability has since changed.
        if (localMinerU && row.options !== serialized) {
          try {
            const snapshot = await get<{engines: Engine[]}>("/api/v1/engines", ctl.signal);
            if (ctl.signal.aborted || !hasToken()) return;
            if (snapshot.data.engines.some(e => e.id === "E01" && e.input_scope === "local_raster" && e.memory_ready === false)) {
              update(row.id, {state:"failed", error:"mineruMemory"});
              if (serial) break;
              continue;
            }
          } catch (error) {
            if (!ctl.signal.aborted) update(row.id, {state:"failed", error});
            break;
          }
        }
        // Retain the same key even if the original request commits during the check.
        // Only replacing the file starts a new submission identity.
        const key = row.key;
        update(row.id, { state: "sending", options: serialized, registry, appliedSchema, submittedEngine, submittedLanguage, submittedLayer, submittedDpi, error: null });
        try {
          const data = await sendUpload(row.file,row.batchKey,key,serialized,ctl.signal);
          confirm(data);
        } catch (err) {
          if (ctl.signal.aborted || !alive.current) break;
          const issue = err instanceof ApiError ? refusedFile(err.status,err.code) : null;
          update(row.id, { state: "failed", error: err,
            // A definite refusal created no task. Keep the key and recheck memory on retry.
            ...(err instanceof ApiError && err.status===429 && err.code==="MINERU_MEMORY_PRESSURE" ? {options:null} : {}),
            issue });
          if (issue) continue;
          if (serial || (err instanceof ApiError && [401, 403, 429, 503].includes(err.status))) break;
        }
      }
    } finally {
      sending.current = false;
      if (alive.current) setBusy(false);
    }
  };
  const currentJobs = queue.flatMap(row => {
    const job = row.job && batch.jobs[row.job];
    return job ? [job] : [];
  });
  const batchId = queue.find(row=>row.batchId)?.batchId;
  const canRecover = batchId && can("trace:read") && can("jobs:create") && can("jobs:read");
  const recover = async (ids: string[]) => {
    if (!canRecover || !batchId || sending.current || !ids.length) return;
    sending.current = true;
    stopRecovery.current = false;
    setRecovering(true);
    setBusy(true);
    const ctl = new AbortController();
    controller.current = ctl;
    try {
      const jobs = currentJobs.filter(job=>ids.includes(job.job_id) && recoverable(job));
      let changed = false;
      await recoverJobs(jobs,batchId,ctl.signal,()=>stopRecovery.current || !alive.current,
        ({job,child,state,error})=>{
          const id = job.job_id;
          const row = queue.find(item=>item.job===id);
          if (!row || !alive.current || state==="paused") return;
          if (state==="sending") update(row.id,{recoveryKey:recoveryKey(id), error:null});
          else if (child) {
            update(row.id, {job:child, recoveredUpload:false, recoveryKey:undefined,
              previous:[...(row.previous ?? []), {job_id:id,status:job.status}]});
            setExcluded(old => old.map(x=>x===id ? child : x));
          } else {
            if (state==="changed") changed = true;
            update(row.id,{error});
          }
        });
      if (changed && alive.current && !ctl.signal.aborted) batch.reload();
    } finally {
      sending.current = false;
      if (alive.current) { setRecovering(false); setBusy(false); }
    }
  };
  const finished = new Set(currentJobs.filter(job => terminalJobStatuses.has(job.status)).map(job => job.job_id));
  const succeeded = new Set(currentJobs.filter(job => job.status === "succeeded" && !job.progress?.first_read?.issues?.affected).map(job => job.job_id));
  const dismissJobs = (ids: Set<string>) => {
    setQueue(rows => rows.filter(row => !row.job || !ids.has(row.job)));
    setExcluded(previous => previous.filter(id => !ids.has(id)));
    setTooMany(false);
  };
  const attention = queue.flatMap((row, index) => {
    const reason = row.job && batch.unavailable.has(row.job) ? t("upload.unavailableJob") : row.issue ? t("fileCheck.blocked") : row.state === "failed" ? t("upload.failed") : null;
    const job = row.job ? batch.jobs[row.job] : undefined;
    const recovery = recoveryReason(job?.status);
    const affected = job?.progress?.first_read?.issues?.affected;
    const label = reason ?? (recovery ? t(recovery) : affected ? t("firstRead.issueCount",{n:affected}) : null);
    return label ? [{row, index, label}] : [];
  });
  const blocked=queue.filter(r=>r.issue).length;
  const checking=comparing || queue.some(r=>r.issue===undefined);
  const pending=queue.filter(r=>!r.job && r.issue===null && r.error!=="removed").length;
  const plans = queue.flatMap(row => {
    if (row.job || row.issue !== null || row.error==="removed") return [];
    const plan = planFor(row);
    return plan.invalid ? [] : [{id:row.id, ...plan}];
  });
  const skippedRisk = new Set(plans.filter(plan=>plan.maySkipAudit).map(plan=>plan.id));
  const verifyCount = plans.filter(plan=>plan.submittedLayer==="verify").length;
  const rasterCount = plans.filter(plan=>!plan.submittedLayer || plan.submittedLayer==="off").length;
  const submitted = queue.filter((r) => r.state === "submitted").length;
  if (original && me) return <UploadResume saved={original} visible={visible} schemas={published.data ?? []}
    forget={() => {setUnavailable(!writeCheckpoint(me,null)); setOriginal(null);}}/>;
  return (
    <div className="upload-page">
      {unavailable && <p role="alert" className="banner warn">{t("checkpoint.unavailable")}</p>}
      <div className="page-heading"><div><h1>{t("upload.title")}</h1><p>{t("upload.subtitle")}</p></div></div>
      {batchId && <BatchReread key={batchId} batchId={batchId} visible={visible} jobs={batch.current?currentJobs:[]} blocked={busy||recovering||!batch.current||finished.size!==currentJobs.length} refresh={batch.reload}/>}
      {/* Preserve search and field selections on return, but hide until the runs are verified. */}
      {batch.preview && <div hidden={!batch.current}>
        <BatchFields jobs={queue.flatMap(row=>row.job && batch.preview?.[row.job] ? [batch.preview[row.job]!] : [])}
          visible={batch.current}/>
      </div>}
      {batch.current && batchId && can("trace:read") && <BatchSteps batchId={batchId} jobs={currentJobs}/>}
      <ModelSetup/>
      {custom.length>0 && can("jobs:create") && can("jobs:read") && <ModelTrial models={custom} selected={engine} choose={setEngine} blocked={busy||recovering}/>}
      {resume?<section className="panel section-panel upload-resume" data-testid="resume-upload">
        <h2>{t("resume.title",{n:resume.items.length})}</h2>
        <p>{t("resume.help")}</p>
        {receipts&&<>
          <p role="status">{t("resume.count",{n:receipts.items.filter(Boolean).length,
            left:receipts.items.filter(item=>!item).length})}</p>
          {receipts.items.some(Boolean)&&<>
            <ul>{receipts.items.map(item=>item&&<li key={item.document_id}>
              <Icon name="file" size={16}/> <span>{item.filename}</span>
            </li>)}</ul>
            <a href={href({name:"jobs",batchId:receipts.batch_id})}>{t("groups.open")} ↗</a>
          </>}
          {receipts.items.some(r=>!r)&&<div className="resume-local">
            <strong role="status">{t("resume.local",{n:staged.size,left:receipts.items.filter(r=>!r).length-staged.size})}</strong>
            <progress aria-label={t("resume.choose")} value={staged.size} max={receipts.items.filter(r=>!r).length}/>
            {staged.size>0&&<ul>{resume.items.map((item,i)=>{
                const file=staged.get(item.key);
                return file&&<li key={item.key}><b>{i+1}.</b><bdi>{file.name}</bdi>
                  <button type="button" className="link" disabled={busy} aria-label={t("upload.remove",{name:file.name})}
                    onClick={()=>{setStaged(old=>{const next=new Map(old);next.delete(item.key);return next;});setResumeError(null);}}>
                    <Icon name="close" size={15}/>
                  </button></li>;
              })}</ul>}
          </div>}
          {receipts.items.some(r=>!r)&&<label className="drop-label" htmlFor="resume-files">
            <strong>{t("resume.choose")}</strong><small>{t("resume.match")}</small>
            <input id="resume-files" type="file" multiple accept={fileTypes}
              disabled={busy||engines.loading||templates.loading||published.loading}
              onChange={e=>{const files=Array.from(e.target.files??[]);e.target.value="";if(files.length)void restore(files);}}/>
          </label>}
        </>}
        {saved===false&&<p className="banner warn">{t("resume.unavailable")}</p>}
        {resumeError&&<p className="banner warn" role="alert">{t(`resume.error.${resumeError}`)}</p>}
        <div className="resume-actions"><button type="button" className="primary" disabled={busy} onClick={()=>void restore()}>{t("resume.check")}</button>
        <button type="button" className="link" disabled={busy} onClick={()=>{
          if(me)saveDraft(me,null);setResume(null);setReceipts(null);setStaged(new Map());
        }}>{t("resume.discard")}</button></div>
      </section>:
      <form onSubmit={e => { e.preventDefault(); void submit(queue); }} className="upload-layout">
        <div className="upload-main">
          <section className={`drop-zone${queue.length ? " has-files" : ""}${drag ? " dragging" : ""}`} onDragOver={(e) => { e.preventDefault(); if (!busy) setDrag(true); }} onDragLeave={() => setDrag(false)} onDrop={(e) => { e.preventDefault(); setDrag(false); choose(Array.from(e.dataTransfer.files)); }}>
            <label className="drop-label" htmlFor="up-file"><span className="drop-icon"><Icon name="upload" size={28}/></span><strong>{t("upload.drop")}</strong><span className="meta">{t("upload.fileHelp")}</span>{office && <span className="meta">{t("office.formats")}</span>}<span className="meta">{t("upload.dropHint")}</span></label>
            <input id="up-file" type="file" multiple accept={fileTypes} aria-label={t("upload.file")} disabled={busy} onChange={(e) => { choose(Array.from(e.target.files ?? [])); e.target.value = ""; }}/>
          </section>
          {!queue.length && (canReread || mobile) && <div className="sample-load">
            <button type="button" onClick={()=>void loadSamples()} disabled={busy}>{t("ocr.load")}</button>
            <button type="button" onClick={()=>void loadSamples(true)} disabled={busy||!templates.data?.some(tpl=>tpl.name==="purchase_receipt")}>{t("receipt.load")}</button>
            <small className="meta">{t("ocr.loadHint")}</small>
            {sampleError && <span role="alert">{t("ocr.loadFault")}</span>}
          </div>}
          {tooMany ? <p className="banner warn" role="alert">{t("upload.tooMany")}</p> : null}
          {queue.length > 0 && <section className="panel section-panel upload-queue" data-testid="upload-queue">
            <div className="section-heading"><h2>{t("upload.queue")}</h2><span className="count-pill num">{queue.length}</span>
              {batchId && can("reviews:read") && <a className="batch-review-open"
                href={href({name:"reviews",batchId})}>{t("inbox.title")} ↗</a>}
              {batchId && <a className="batch-open" href={href({name:"jobs",batchId})}>{t("groups.open")} · {batchId.slice(-8)}</a>}
              {succeeded.size > 0 && <button type="button" disabled={busy}
                onClick={() => dismissJobs(succeeded)}>{t("upload.clearSucceeded", {n:succeeded.size})}</button>}
            </div>
            {batch.unavailable.size > 0 && <div className="banner warn" role="status">
              {t("upload.missingJobs",{n:batch.unavailable.size})}{" "}
              <button type="button" className="link" disabled={busy} onClick={batch.reload}>{t("upload.refreshJobs")}</button>
            </div>}
            {attention.length > 0 && queue.length > 1 && <div className="queue-attention">
              <strong>{t("upload.attention", {n:attention.length})}</strong>
              {attention.map(({row,index,label})=><button type="button" key={row.id}
                title={row.file.name} aria-controls={row.id} onClick={()=>{
                  const target=document.getElementById(row.id);
                  target?.focus({preventScroll:true});
                  target?.scrollIntoView({block:"center",inline:"nearest"});
                }}>
                <span className="num">{index+1}</span>
                <bdi>{row.file.name}</bdi>
                <span>{label} ↓</span>
              </button>)}
            </div>}
            <FilenamePanel rows={queue} targets={routingTargets} busy={busy||templates.loading||published.loading}
              change={choices=>setQueue(rows=>rows.map(row=>{
                const choice = choices.get(row.id);
                if (choice === undefined || row.state !== "waiting" || row.stamp || row.issue !== null) return row;
                if (choice === null) return row.filenameMatch ? {...row,schemaChoice:null,filenameMatch:undefined} : row;
                return row.schemaChoice === null ? {...row,schemaChoice:choice.template,filenameMatch:choice.term} : row;
              }))}/>
            {office && queue.some(row=>isOffice(row.file.name)) && <p className="banner info">{t("office.help")}</p>}
            {comparing && <p className="meta" role="status">{t("fileCheck.comparing")}</p>}
            {compared && !comparison.matches && <p className="banner warn" role="status">{t("fileCheck.compareFailed")}</p>}
            {unsubmitted > 0 && <p className="banner warn" data-testid="pending-files">
              {t("upload.unsaved", { n: unsubmitted })}
              {preparing?<span> {t("resume.preparing")}</span>:saved!==null&&
                <span> {t(saved?"resume.saved":"resume.unavailable")}</span>}
            </p>}
            {duplicates.size > 0 && cleanable && <p className="banner warn" role="status">
              {t("fileCheck.duplicates", {n:duplicates.size, count:removable.size})}
              {removable.size>0 && <button type="button" className="link" disabled={busy} onClick={() =>
                setQueue(rows => rows.filter(row => row.state !== "waiting" || !removable.has(row.id)))}>
                {t("fileCheck.removeCopies")}
              </button>}
            </p>}
            {blocked>0 && <p className="banner warn" role="status">{t(pending?"fileCheck.summary":"fileCheck.remaining",{blocked,pending})}</p>}
            {local.length>1 && queue.some(row=>!row.job) && <p className="meta engine-hint">{t(hasBothModels?"upload.engineHint":"upload.localHint")}</p>}
            {!checking && !busy && (plans.length>1 || (plans.length===1 && engine==="multi")) &&
              <div className="upload-plan" data-testid="upload-plan">
                <div className="plan-counts" aria-live="polite">
                  <strong>{t("plan.ready",{n:plans.length})}</strong>
                  <span>{t("plan.verify",{n:verifyCount})}</span>
                  <span>{t("plan.raster",{n:rasterCount})}</span>
                  <span>{t("plan.policy",{n:plans.length-verifyCount-rasterCount})}</span>
                </div>
                {skippedRisk.size>0 && <div className="banner warn">
                  {t("plan.skip",{n:skippedRisk.size})}
                  <button type="button" className="link" onClick={()=>setQueue(rows=>rows.map(row=>
                    skippedRisk.has(row.id) ? {...row,textLayer:"verify"} : row))}>
                    {t("plan.fix",{n:skippedRisk.size})}
                  </button>
                </div>}
              </div>}
            {canRecover && <BatchRecovery jobs={currentJobs} busy={busy} running={recovering}
              onSubmit={ids=>void recover(ids)} stop={()=>{stopRecovery.current = true;}}/>}
            {canExport && submitted > 0 && <BatchDownload selected={selected} jobs={currentJobs} latest refresh={batch.reload}
              scope={queue.map(row=>({target:row.id,name:row.file.name,jobId:row.job,
                pendingReason:row.job?(batch.unavailable.has(row.job)?t("upload.unavailableJob"):undefined):row.issue?t("fileCheck.blocked"):row.issue===undefined?t("fileCheck.checking"):
                  row.state==="failed"?t("upload.failed"):row.state==="sending"?t("upload.sending"):t("upload.waiting")
              }))}/>}
            {batch.error ? <ErrorBanner error={batch.error} onRetry={batch.reload}/> : null}
            <div className="table-scroll"><table className="data"><thead><tr>
              <th>{t("upload.file")}</th><th>{t("upload.fileSettings")}</th><th>{t("jobs.status")}</th><th>{t("workbench.timeline")}</th><th>{t("jobs.actions")}</th>
            </tr></thead><tbody>{queue.map(row => {
              const job = row.job ? batch.jobs[row.job] : null;
              const unavailable = !!row.job && batch.unavailable.has(row.job);
              const recognize = job?.progress?.steps?.find(step=>step.node_id==="recognize");
              const file = planFor(row);
              const duplicate=duplicates.get(row.id);
              const replace = (row.issue || replaceableJob(job)) && can("jobs:create") ?
                <label className="replace-upload">
                  {t(row.job?"fileCheck.corrected":"fileCheck.replace")}
                  <input type="file" className="sr-only" accept={fileTypes} disabled={busy}
                    aria-label={t("fileCheck.replaceFile",{name:row.file.name})}
                    onChange={e=>{replaceRejected(row,e.target.files?.[0]);e.target.value="";}}/>
                </label> : null;
              return <tr key={row.id} id={row.id} tabIndex={-1}><td><div className="document-cell">{canExport && job?.result_revision != null && <input type="checkbox"
                  aria-label={t("batchDownload.include", { file: row.file.name })} checked={!excluded.includes(job.job_id)}
                  onChange={e => { const checked = e.target.checked; setExcluded(ids => checked ? ids.filter(id => id !== job.job_id) : [...ids, job.job_id]); }}/>}<Icon name="file" size={20}/>
                <span className="queue-file" title={row.file.name}>{row.file.name}</span></div>
                <small className="meta file-size">{number(Math.ceil(row.file.size / 1024))} KB</small>
                {nameHints.has(row.id) && <small className="meta file-size">{nameHints.get(row.id)}</small>}
                {duplicate && <p className="file-warning">
                  {t("fileCheck.sameContent",{name:duplicate.name})}
                  {duplicate.position && <small> · {duplicate.position}</small>}
                  {cleanable && <small> · {t(removable.has(row.id)?"fileCheck.redundant":"fileCheck.keep")}</small>}
                </p>}
                {row.issue && <p className="file-warning">{typeof row.issue==="string" ?
                  t(`fileCheck.${row.issue}`) : t("fileCheck.mismatch",{actual:row.issue.actual})}</p>}
                {row.job && <code className="meta mono">{row.job}</code>}
                {job && (replace || job.error_code==="ENGINE_MEMORY_LIMIT") && <StopGuidance job={job}/>}
                {row.previous?.length ? <details className="recovery-history">
                  <summary>{t("recover.history",{n:row.previous.length})}</summary>
                  {row.previous.map(old=><a key={old.job_id}
                    href={href({name:"workbench",jobId:old.job_id,tab:"timeline"})}>
                    <Status value={old.status}/> {old.job_id}
                  </a>)}
                </details> : null}
                {row.recoveryKey && row.error && recoveryIssue(row.error)==="unknown" ?
                  <p className="stop-guidance">{t("recover.uncertain")}</p> : null}
                {row.recoveredUpload && <p role="status" className="stop-guidance">{t("upload.alreadyReceived")}</p>}
                {row.error === "removed" ? <p role="alert" className="file-warning">{t("checkpoint.removed")}</p> : row.error === "checkReceipt" ? <p role="alert" className="file-warning">{t("upload.checkReceipt")}</p> : row.error === "mineruMemory" ? <p role="alert" className="file-warning">{t("upload.mineruMemory")}</p> : row.error === "unavailableSchema" ? <p role="alert">{t("upload.unavailableSchema")}</p> : row.error ? <ErrorBanner error={row.error}/> : null}</td>
                <td><div className="queue-options">{row.state === "submitted" ? <>
                  {row.submittedEngine && !job?.record_summary && <small className="meta">{t("upload.requestedEngine",{engine:row.submittedEngine})}</small>}
                  <span>{job?.record_summary?t("record.origin",{n:job.record_summary.source_revision}):job?.template_result?.reason ? t("template.hold") : templateName(job?.template_result?.label ?? row.appliedSchema ?? "")}</span>{!job?.record_summary&&<small className="meta">{languageLabels[row.submittedLanguage ?? "auto"]}</small>}
                  {!job?.record_summary && row.submittedLayer && <small className="meta">{layerLabels[row.submittedLayer]}{row.submittedDpi&&" · "+dpiText(row.submittedDpi)}</small>}</> : <>
                  {(local.length>1 || row.engineChoice) && <select aria-label={t("upload.engineFor",{name:row.file.name})}
                    disabled={busy || engines.loading} value={row.engineChoice ?? ""}
                    onChange={e=>update(row.id,{engineChoice:e.target.value || undefined})}>
                    <option value="">{t("upload.inheritEngine")}{batchEngine && " · "+batchEngine}</option>
                    {local.map(e=><option key={e.id} value={e.id}>{e.name}</option>)}
                    {file.invalid && row.engineChoice && <option disabled value={row.engineChoice}>{t("upload.engineGone")}</option>}
                  </select>}
                  <select aria-label={t("upload.templateFor", {name: row.file.name})} disabled={busy}
                  value={row.schemaChoice ?? "inherit"} onChange={e => update(row.id, { filenameMatch:undefined, schemaChoice: e.target.value === "inherit" ? null : e.target.value })}>
                  <option value="inherit">{t("upload.inheritTemplate")} · {batchTemplate}</option>{schemaOptions}
                </select>
                  {row.filenameMatch && <small className="meta">{t("routing.matched",{word:row.filenameMatch})}</small>}
                  <select aria-label={t("upload.languageFor", {name: row.file.name})} disabled={busy||file.mobile}
                    value={file.mobile?"inherit":row.languageChoice ?? "inherit"} onChange={e => update(row.id, { languageChoice: e.target.value === "inherit" ? null : e.target.value })}>
                    <option value="inherit">{file.mobile ? t("upload.autoLanguage") : t("upload.inheritLanguage", {language: languageLabels[languages] ?? languages})}</option>{languageOptions}
                  </select>
                  {isPaged(row.file) && <select aria-label={t("upload.textFor", {name: row.file.name})} disabled={busy||file.rasterOnly}
                    value={file.rasterOnly?"off":row.textLayer ?? "inherit"} onChange={e => update(row.id, { textLayer: e.target.value === "inherit" ? undefined : e.target.value as TextLayer })}>
                    <option value="inherit">{t("upload.textInherit", {mode: layerLabels[textLayer ?? defaultLayer(row.engineChoice ?? engine)]})}</option>
                    {layerOptions}
                  </select>}
                  {file.maySkipAudit && !row.issue && <small className="file-warning">{t("plan.row")}</small>}
                  {(orientation||deskew||recovery)&&<small className="meta scan-summary">
                    {file.scanOptions ? [orientation&&file.canOrient&&t("scanOption.turn"),(deskew||recovery)&&t("scanOption.tilt"),recovery&&t("scanOption.recover")].filter(Boolean).join(" · ") : t("scanOption.skipped")}
                  </small>}
                  {file.localPdf ? <details className="queue-resolution">
                    <summary><span className="queue-dpi">{dpiText(file.submittedDpi??"200")}</span> · {t(row.dpiChoice?"upload.customDpi":"upload.editDpi")}</summary>
                    <select aria-label={t("upload.dpiFor",{name:row.file.name})} value={row.dpiChoice??""} disabled={busy}
                      onChange={e=>update(row.id,{dpiChoice:e.target.value||undefined})}>
                      <option value="">{t("upload.inheritDpi")}</option>
                      {["200","250","300","400"].map(d=><option key={d} value={d}>{dpiText(d)}</option>)}
                    </select>
                    <small className="meta">{t("ocr.pixels")}</small>
                  </details> : isPaged(row.file) && <small className="meta queue-dpi">{dpiText(file.submittedDpi??"200")}</small>}</>}</div></td>
                <td>{job ? <><Status value={job.status}/><BatchReviewLinks job={job}/>{job.error_code && <small>{job.error_code}</small>}</>
                  : unavailable ? <span className="status err">{t("upload.unavailableJob")}</span>
                  : row.issue ? <span className="status err">{t("fileCheck.blocked")}</span>
                  : row.issue===undefined ? <span className="status muted">{t("fileCheck.checking")}</span>
                  : <span className={`status ${row.state === "failed" ? "err" : "muted"}`}>{t(`upload.${row.state}`)}</span>}</td>
                <td>{job ? <BatchProgress job={job}/> : "—"}</td>
                <td>{row.job ? <>
                  {!unavailable && <a href={href({ name: "workbench", jobId: row.job })}>{t("upload.open")}</a>}
                  {job?.progress?.first_read?.issues && <a className="dismiss-job" href={href({name:"workbench",jobId:job.job_id,
                    tab:"timeline",focus:recognize && {id:recognize.node_id,attempt:recognize.attempt,issue:"affected"}})}>
                    {t("firstRead.issueCount",{n:job.progress.first_read.issues.affected})} ↗
                  </a>}
                  {replace}
                  {replace && <small className="stop-guidance">{t("fileCheck.keepOriginal")}</small>}
                  {(unavailable || (job && finished.has(job.job_id) && !succeeded.has(job.job_id))) && <button type="button" className="link dismiss-job" disabled={busy}
                    aria-label={t("upload.dismissNamed",{name:row.file.name})}
                    onClick={()=>dismissJobs(new Set([row.job!]))}>{t("upload.dismiss")}</button>}
                </> : <>
                  {row.issue ? replace : row.state === "failed" && row.error!=="removed" && <button type="button" disabled={busy||bodyInvalid} onClick={() => void submit([row])}>{t("state.retry")}</button>}
                  <button className="icon-button" type="button" disabled={busy} aria-label={t("upload.remove", { name: row.file.name })} onClick={() => setQueue(q => q.filter(x => x.id !== row.id))}><Icon name="close" size={15}/></button>
                </>}</td></tr>;
            })}</tbody></table></div>
          </section>}
          {queue.length > 1 && pending > 0 && can("jobs:read") && <div className="serial-upload">
            {supportsExact && <label><input id="up-exact" type="checkbox" checked={exact} disabled={busy}
              onChange={e=>setExact(e.target.checked)}/> {t("checkpoint.exact")}</label>}
            <label><input type="checkbox" checked={serial} disabled={busy}
              onChange={event=>{setSerial(event.target.checked);setPaused(false);}}/> {t("serial.label")}</label>
            <small className="meta">{t("serial.hint")}</small>
            {waitingFor && <div role="status">{t("serial.wait",{file:waitingFor})}
              <button className="link" type="button" onClick={()=>controller.current?.abort()}>{t("serial.pause")}</button>
            </div>}
            {paused && <p role="status">{t("serial.paused")}</p>}
          </div>}
          <div className="upload-submit"><span className="meta" role="status">{queue.length ? t("upload.completed", { done: submitted, total: queue.length }) : ""}</span>{(queue.length === 0 || submitted < queue.length) && <button type="submit" className="primary" disabled={busy || engines.loading || checking || !pending || bodyInvalid}><Icon name="upload" size={16}/>{waitingFor ? t("serial.waiting") : busy ? t("upload.sending") : checking ? t("fileCheck.checking") : blocked && pending ? t("fileCheck.submit",{pending}) : queue.some((r) => r.state === "failed") ? t("upload.retry") : t("upload.submit")}</button>}</div>
        </div>
        <aside className="upload-settings">
          <section className="panel section-panel"><div className="section-heading"><h2>{t("upload.settings")}</h2><Icon name="admin" size={17}/></div><label htmlFor="up-mode">{t("upload.mode")}</label><select id="up-mode" value={mode} disabled={busy || engine==="multi" || mobileGlm || engine==="duo" || engine==="pair"} onChange={(e) => setMode(e.target.value as Mode)}>{MODES.map((m) => <option key={m} value={m}>{t(`upload.mode.${m}`)}</option>)}</select><label htmlFor="up-engine">{t("upload.engines")}</label><select id="up-engine" value={engine} disabled={busy || engines.loading} onChange={(e) => {setEngine(e.target.value);if(e.target.value==="duo")setMode("audit");if(e.target.value==="multi" || e.target.value==="mobile-glm"){setMode("audit");if(regionMode&&!schema)setSchema("purchase_contract");}if(e.target.value==="pair")setMode("accurate");}}><option value="">{t(localDefault?"ocr.profile":"ocr.default")} · {available.find(e=>e.default)?.name??"—"}</option>
            {custom.length>0 && local.length>1 && <option value="duo">{t("models.duo")}</option>}
            {dynamicReaders.length>=2 && <option value="dynamic">{t(scopedMobile?"ocr.cpuSelect":localDefault?"ocr.localDefault":"upload.autoEngine")}</option>}
            {hasPair && <option value="pair">{t("ocr.pair")} · MinerU + GLM-OCR</option>}
            {scopedMobile && <option value="mobile-glm">PP-OCRv5 Mobile + GLM-OCR · {t(regionMode??"ocr.localCompare")}</option>}
            {compareReaders.length>=2 && <option value="multi">{t(regionMode??(scopedGlm?"ocr.localCompare":"ocr.multi"))} · {compareReaders.map(e=>e.name).join(" + ")}</option>}
            {available.filter(en=>en.input_scope!=="pinned_pdf_pages").map((en) =>
              <option key={en.id} value={en.id}>{en.id} · {en.name}</option>)}</select>
            {!engine&&custom.length>0&&!available.some(e=>e.default)&&<p role="status" className="banner warn">{t("trial.noDefault")}</p>}
            {engine==="duo" && <fieldset className="custom-pair">
              <legend>{t("models.duo")}</legend>
              {duo.map((value,i)=><label key={i}>{t("models.slot",{n:i+1})}
                <select disabled={busy} value={value} onChange={e=>{
                  const next=[...duo];
                  if(next[1-i]===e.target.value)next[1-i]=value;
                  next[i]=e.target.value;
                  setPairChoice(next);
                }}>
                  {!value&&<option value="" disabled>{t("models.choose")}</option>}
                  {local.map(entry=><option key={entry.id} value={entry.id}>{entry.name}</option>)}
                </select>
              </label>)}
            </fieldset>}
            {(engine==="duo"||custom.some(e=>e.id===engine))&&<p className="banner info">{t("models.textOnly")}</p>}
            {engine==="pair" && <p className="meta">{t("ocr.pairScope")}</p>}
            {mobileGlm && scopedMobile && <section className="mobile-ocr" aria-label={t("ocr.scopedMobile")}>
              <header><strong>{t("ocr.scopedMobile")}</strong><span>{pinnedDpi} DPI</span></header>
              <dl className="reader-priority">
                <dt>PP-OCRv5 Mobile</dt><dd>{t("ocr.scopedMobileFirst")}</dd>
                <dt>GLM-OCR</dt><dd>{t(regionMode??"ocr.localCompare")}</dd>
              </dl>
              <p>{t(glmScope?.mixed_pages?"ocr.mixedScopeHelp":regionMode?"ocr.scopedMobileRegion":"ocr.scopedMobilePage")}</p>
              <small>{t("ocr.scopedMobileFallback")}</small>
            </section>}
            {pinnedPdf && !mobileGlm && <p className="banner info">{t(regionMode?`${regionMode}Help`:"ocr.scopedPages")}</p>}
            {engines.error ? <ErrorBanner error={engines.error} onRetry={engines.reload}/> : null}
            {cpuMobile && <LocalRouting engine={engine} mode={mode} scanTools={cpuOnly}/>}
            <label htmlFor="up-dpi">{t("ocr.resolution")}</label>
            {engine==="pair"?<select id="up-dpi" value={pairDpi} onChange={e=>setPairDpi(e.target.value)} disabled={busy}>
              {["120","200","250","300","400"].map(d=><option key={d} value={d}>{d} DPI</option>)}
            </select>:<select id="up-dpi" value={pinnedPdf?pinnedDpi:resolution==="adaptive"&&(!canReread||skipRepair)?"200":resolution} onChange={e=>setResolution(e.target.value)} disabled={busy||pinnedPdf}>
              <option value="auto">{mobile ? t("ocr.default")+" · 200 DPI" : t("ocr.autoDpi")}</option>
              <option value="200">{t("ocr.standard")}</option><option value="adaptive" disabled={!canReread||skipRepair}>{t("ocr.adaptive")}</option>
              <option value="250">250 DPI</option><option value="300">300 DPI</option><option value="400">400 DPI</option>
            </select>}<p className="meta">{t(engine==="pair"?"ocr.pairDpi":resolution==="auto"&&cpuOnly?"ocr.autoDpiHelp":resolution==="adaptive"&&canReread&&!skipRepair?(cpuMobile?"ocr.mobileReread":"ocr.advice"):"ocr.pixels")}</p>
            {offerPairs && <div className="orientation-option">
              <label><input id="up-page-pairs" type="checkbox" checked={parallelPages} disabled={busy}
                onChange={e=>setParallelPages(e.target.checked)}/>{t("ocr.pairPages")}</label>
              <small>{t("ocr.pairPagesHelp")}</small>
            </div>}
            <div className="orientation-option">
              <label><input id="up-skip-repair" type="checkbox" checked={skipRepair} disabled={busy}
                onChange={e=>setSkipRepair(e.target.checked)}/>{t("upload.skipRepair")}</label>
              <small>{t("upload.skipHelp")}</small>
            </div>
            {canOrient && <div className="scan-preset">
              <button type="button" id="scan-preset" disabled={busy||scanPreset}
                onClick={()=>{setSchema("auto");setOrientation(true);setDeskew(true);}}>
                {t(scanPreset ? "scanPreset.active":"scanPreset.apply")}
              </button>
              <small>{t("scanPreset.description")}</small>
            </div>}
            {showOrientation && <div className="orientation-option">
              <label><input id="up-orientation" type="checkbox" checked={orientation} disabled={busy}
                onChange={e=>setOrientation(e.target.checked)}/>{t("direction.enable")}</label>
              <small>{t("direction.help")}</small>
            </div>}
            {showPreprocessing && <div className="orientation-option">
              <label><input id="up-deskew" type="checkbox" checked={deskew||recovery} disabled={busy||recovery}
                onChange={e=>setDeskew(e.target.checked)}/>{t("scan.enable")}</label>
              <small>{t("scan.help")}</small>
            </div>}
            {showPreprocessing && <div className="orientation-option">
              <label><input id="up-recovery" type="checkbox" checked={recovery} disabled={busy}
                onChange={e=>setRecovery(e.target.checked)}/>{t("scanRecovery.enable")}</label>
              <small>{t("scanRecovery.help")}</small>
            </div>}
            <label htmlFor="up-language">{t("upload.languages")}</label>
          <select id="up-language" disabled={busy||mobile} value={mobile?"auto":languages} onChange={e => setLanguages(e.target.value)}>
            {languageOptions}
          </select>{mobile ? <p className="banner info">{t(basic?"ocr.mineru4":"ocr.mobile")}</p> : languages === "auto" && <small className="meta">{["auto","purchase_receipt"].includes(schema) && cpuOnly ? t("template.language") : t("upload.recommended")}</small>}
          {engine==="multi" && !rasterOnly && <p className="meta">{t("plan.audit")}</p>}
          <label htmlFor="up-layer">{t("upload.textLayer")}</label>
          <select id="up-layer" value={rasterOnly?"off":textLayer ?? defaultLayer(engine)} disabled={busy||rasterOnly} onChange={e => setTextLayer(e.target.value as TextLayer)}>
            {layerOptions}
          </select>
          <small className="meta">{pinnedPdf?t("ocr.scopedLayer",{n:Number(pinnedDpi)}):t(engine==="pair"?"ocr.pairLayer":"upload.textHelp")}</small>
          <label htmlFor="up-schema">{t("upload.schema")}</label><select id="up-schema" value={schema} disabled={busy || templates.loading} onChange={(e) => setSchema(e.target.value)}>{schemaOptions}<option value="body">{t("body.title")}</option></select>
          {schema==="body" && <BodyPanel rules={bodyRules} setRules={setBodyRules} targets={routingTargets} invalid={bodyInvalid} busy={busy}/>}{published.error ? <ErrorBanner error={published.error} onRetry={published.reload}/> : null}{templates.error ? <ErrorBanner error={templates.error} onRetry={templates.reload}/> : null}<p className="meta policy-note">{schema==="auto" ? t("template.hint") : t("upload.scopeHint")}</p>
          {schema==="auto" && cpuOnly && resolution==="200" && languages!=="eng" &&
            <button type="button" disabled={busy} onClick={()=>setResolution("250")}>{t("template.suggest")}</button>}
          </section>
          <section className="policy-panel"><Icon name="shield" size={22}/><h3>{t("upload.safety")}</h3><p>{t("upload.safetyHint")}</p></section>
        </aside>
      </form>}
    </div>
  );
}
