import { useEffect, useRef, useState } from "react";

import { post } from "../api/client";
import { useI18n } from "../i18n";
import { ErrorBanner } from "./common";

interface Verification {
  checked: number; readable: number; wires_checked: number; non_artifact_refs?: number;
  rasters_verified?: number; rasters_cached?: number; rasters_legacy?: number;
  raster_mismatch?: {invocation_id: string; node_id: string}[];
  unavailable: {kind: string; artifact_id: string; reason: string}[];
  wire_mismatch: {manifest_id: string; node_id: string}[];
}

export function TraceVerification({ jobId }: { jobId: string }) {
  const { t } = useI18n();
  const controller = useRef<AbortController | null>(null);
  const [result, setResult] = useState<Verification | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => () => controller.current?.abort(), []);
  const verify = async () => {
    if (controller.current) return;
    const ctl = new AbortController();
    controller.current = ctl;
    setBusy(true);
    setError(null);
    setResult(null);
    try {
      const response = await post<Verification>(`/api/v1/jobs/${encodeURIComponent(jobId)}/trace/replay`, undefined, {signal: ctl.signal});
      if (!ctl.signal.aborted) setResult(response.data);
    } catch (err) {
      if (!ctl.signal.aborted) setError(err);
    } finally {
      controller.current = null;
      if (!ctl.signal.aborted) setBusy(false);
    }
  };
  return <section className="trace-verification">
    <button type="button" disabled={busy} onClick={() => void verify()}>{t(busy ? "traceVerification.busy" : "traceVerification.run")}</button>
    {error ? <ErrorBanner error={error}/> : null}
    {result && <div role="status">
      <p>{t("traceVerification.artifacts", {ok: result.readable, total: result.checked})}</p>
      <p>{t("traceVerification.wires", {total: result.wires_checked, bad: result.wire_mismatch.length})}</p>
      {!!result.non_artifact_refs && <p>{t("traceVerification.other", {n: result.non_artifact_refs})}</p>}
      {result.rasters_verified!=null && <p className="trace-raster" data-error={!!result.raster_mismatch?.length}>
        {t("traceVerification.rasters",{n:result.rasters_verified,c:result.rasters_cached??0})}
        {!!result.rasters_legacy && <> · {t("traceVerification.legacy",{n:result.rasters_legacy})}</>}
        {!!result.raster_mismatch?.length && <> · {t("traceVerification.mismatch",{n:result.raster_mismatch.length})}</>}
      </p>}
      {result.unavailable.length + result.wire_mismatch.length + (result.raster_mismatch?.length??0) > 0 && <details>
        <summary>{t("traceVerification.issues")}</summary><ul>
          {result.unavailable.map(item => <li key={item.kind + item.artifact_id}><code>{item.artifact_id}</code> · {item.reason}</li>)}
          {result.raster_mismatch?.map(item=><li key={item.invocation_id}>
            <code>{item.invocation_id}</code> · {item.node_id} · {t("traceVerification.invalid")}</li>)}
          {result.wire_mismatch.map(item => <li key={item.manifest_id}><code>{item.manifest_id}</code> · {item.node_id}</li>)}
        </ul>
      </details>}
    </div>}
  </section>;
}
