import { useEffect, useRef, useState } from "react";

import { hasToken } from "../api/client";
import type { SchemaRow } from "../api/types";
import { useI18n } from "../i18n";
import { href } from "../router";
import { useSession } from "../session";
import { BatchProgress, BatchReviewLinks } from "./BatchProgress";
import { Confirm, ErrorBanner, Status, useAsync } from "./common";
import { Icon } from "./Icon";
import { useTemplateName } from "./TemplateRoute";
import { fingerprint, resolveUploads, restoreSettings, sendUpload, type Checkpoint, type Resolution } from "./uploadCheckpoint";
import { useBatchJobs } from "./useBatchJobs";

function outstanding(saved: Checkpoint, data: Resolution) {
  const done = new Set([...data.removed, ...data.received.map(r => r.index)]);
  return saved.slots.flatMap((_, i) => done.has(i) ? [] : [i]);
}

export function UploadResume({ saved, schemas, visible, forget }: {
  saved: Checkpoint; schemas: SchemaRow[]; visible: boolean; forget: () => void;
}) {
  const { t } = useI18n();
  const { can } = useSession();
  const templateName = useTemplateName();
  const [busy,setBusy] = useState(false);
  const [confirm,setConfirm] = useState(false);
  const [ignored,setIgnored] = useState(0);
  const [matched,setMatched] = useState<Map<number,File>>(new Map());
  const [failure,setFailure] = useState<unknown>(null);
  const ctl = useRef<AbortController | null>(null);
  useEffect(() => () => ctl.current?.abort(), []);
  const receipt = useAsync(s => resolveUploads(saved.batchKey,saved.slots,s), [saved]);
  const {data,loading,error} = receipt;
  const rows = data?.received.map(r => ({job:r.job_id, documentId:r.document_id, batchId:data.batch_id})) ?? [];
  const batch = useBatchJobs(rows,visible);
  const pending = data ? outstanding(saved,data) : [];
  const ready = pending.filter(i => matched.has(i) && restoreSettings(saved.slots[i]!,schemas));
  const locked = busy || loading || !!error || !data;
  const run = async (files?: File[]) => {
    if (locked || ctl.current) return;
    const controller = new AbortController();
    const {signal} = controller;
    ctl.current = controller;
    setBusy(true);
    setFailure(null);
    try {
      if (files) {
        const next = new Map(matched);
        let skipped = 0;
        if (files.length > 20) { setFailure("upload.tooMany"); return; }
        for (const file of files) {
          if (file.size > 100 * 2 ** 20) { skipped++; continue; }
          const hash = await fingerprint(file,saved.batchKey,signal);
          const index = pending.find(i => !next.has(i) && saved.slots[i]?.fingerprint === hash);
          if (index === undefined) skipped++;
          else next.set(index,file);
        }
        if (!signal.aborted) { setMatched(next); setIgnored(skipped); }
        return;
      }
      // Another tab or a delayed POST may have completed since the initial read.
      let current = await resolveUploads(saved.batchKey,saved.slots,signal);
      if (signal.aborted) return;
      receipt.set(current);
      for (const index of outstanding(saved,current)) {
        const file = matched.get(index);
        const slot = saved.slots[index]!;
        const options = restoreSettings(slot,schemas);
        if (!file || !options) continue;
        if (saved.expires <= Date.now()) { setFailure("checkpoint.expired"); return; }
        if (signal.aborted || !hasToken()) return;
        const r = await sendUpload(file,saved.batchKey,slot.key,options,signal);
        if (signal.aborted) return;
        current = {...current, received:[...current.received,{index,...r}]};
        receipt.set(current);
      }
      setMatched(old => new Map([...old].filter(([i]) => outstanding(saved,current).includes(i))));
      setIgnored(0);
    } catch (err) {
      if (!signal.aborted) {
        setFailure(err);
        if (!files) receipt.reload();
      }
    } finally {
      ctl.current = null;
      if (!signal.aborted) setBusy(false);
    }
  };
  return <div className="upload-page resume" data-testid="resume">
    <div className="page-heading"><div><h1>{t("checkpoint.title")}</h1>
      <p>{t("checkpoint.privacy")}</p></div>
      <button disabled={busy} onClick={() => data && !pending.length ? forget() : setConfirm(true)}>{t("checkpoint.new")}</button>
    </div>
    <Confirm open={confirm} message={t("checkpoint.discard")} onConfirm={forget} onClose={() => setConfirm(false)}/>
    {error ? <ErrorBanner error={error} onRetry={receipt.reload}/> : null}
    {loading && <p role="status">{t("state.loading")}</p>}
    {data && <section className="panel section-panel upload-queue">
      <div className="section-heading">
        <h2 role="status">{t("upload.completed",{done:data.received.length,total:saved.slots.length})}</h2>
        <progress aria-label={t("upload.queue")} max={saved.slots.length} value={data.received.length}/>
        {data.received.length > 0 && <>
          {can("reviews:read") && <a className="batch-review-open" href={href({name:"reviews",batchId:data.batch_id})}>{t("inbox.title")} ↗</a>}
          <a className="batch-open" href={href({name:"jobs",batchId:data.batch_id})}>{t("groups.open")} · {data.batch_id.slice(-8)}</a>
        </>}
      </div>
      {pending.length > 0 && <div className="resume-select">
        <Icon name="upload" size={24}/>
        <div><strong>{t("checkpoint.missing",{n:pending.length})}</strong>
          <p>{t("checkpoint.hint")}</p>
          {ignored > 0 && <small role="status">{t("checkpoint.skipped",{n:ignored})}</small>}</div>
        <label className="resume-picker">{t("checkpoint.choose")}
          <input id="resume-files" type="file" multiple disabled={locked}
            onChange={e=>{void run(Array.from(e.target.files ?? []));e.target.value="";}}/>
        </label>
        <button className="primary" disabled={locked || !ready.length} onClick={()=>void run()}>
          {busy ? t("checkpoint.working") : t("checkpoint.send",{n:ready.length})}
        </button>
      </div>}
      {(failure === "upload.tooMany" || failure === "checkpoint.expired") ? <p role="alert">{t(failure)}</p> : failure ? <ErrorBanner error={failure}/> : null}
      {batch.error ? <ErrorBanner error={batch.error} onRetry={batch.reload}/> : null}
      <div className="table-scroll"><table className="data"><thead><tr>
        <th>#</th><th>{t("upload.file")}</th><th>{t("upload.fileSettings")}</th>
        <th>{t("jobs.status")}</th><th>{t("workbench.timeline")}</th>
      </tr></thead><tbody>{saved.slots.map((slot,i) => {
        const ack = data.received.find(r=>r.index===i);
        const job = ack && Object.values(batch.jobs).find(j=>j.document_id===ack.document_id);
        const removed = data.removed.includes(i);
        const template = schemas.find(s=>s.id===slot.registry);
        const settings = slot.settings;
        return <tr key={slot.key}><td className="num">{i+1}</td><td>
          {job ? <a href={href({name:"workbench",jobId:job.job_id})}>{job.filename || job.job_id}</a>
            : ack ? t("upload.submitted") : removed ? "—" : matched.get(i)?.name ?? t("checkpoint.reselect")}
        </td><td>
          {slot.registry ? template ? template.name+" · v"+template.version : t("upload.unavailableSchema")
            : templateName(settings.auto_template ? "auto" : slot.template ?? "")}
          <div className="meta">{[settings.engines?.join(" + "), t(`upload.mode.${settings.mode}`),
            settings.languages === "auto" ? t("upload.autoLanguage") : t(`script.${settings.languages}`),
            settings.native_text && t(({off:"upload.textOff",verify:"upload.textVerify",auto:"upload.textAuto"} as const)[settings.native_text]),
            settings.page_parallelism===2 && t("ocr.pairPages"),
            settings.high_res_roi ? t("ocr.adaptive") : settings.dpi && settings.dpi+" DPI"].filter(Boolean).join(" · ")}</div>
        </td><td>{job ? <><Status value={job.status}/><BatchReviewLinks job={job}/></> :
          <span className="status muted">{ack ? t("upload.submitted") : removed ? t("checkpoint.removed") :
            matched.has(i) ? t("upload.waiting") : t("checkpoint.pending")}</span>}</td>
        <td>{job ? <BatchProgress job={job}/> : "—"}</td></tr>;
      })}</tbody></table></div>
    </section>}
  </div>;
}
