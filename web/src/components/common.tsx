import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";

import { ApiError } from "../api/client";
import { hasKey, useI18n } from "../i18n";

const TONE: Record<string, "ok" | "warn" | "err" | "muted" | "info"> = {
  succeeded: "ok",
  accepted: "ok",
  corrected: "ok",
  resolved: "ok",
  reviewed: "ok",
  confirmed: "ok",
  partial: "warn",
  needs_review: "warn",
  provisional: "warn",
  open: "warn",
  in_progress: "info",
  claimed: "info",
  awaiting_second_review: "warn",
  dismissed: "muted",
  running: "info",
  queued: "muted",
  pending: "muted",
  proposed: "muted",
  stale: "muted",
  cancelled: "muted",
  cancelling: "muted",
  skipped: "muted",
  failed: "err",
  rejected: "err",
  unreadable: "err",
  missing: "err",
  unsupported: "err",
};
const ICON = { ok: "✓", warn: "!", err: "✕", muted: "·", info: "›" } as const;

export function Status({ value, kind = "status" }: { value: string; kind?: "status" | "disposition" }) {
  const { t } = useI18n();
  const tone = TONE[value] ?? "muted";
  const key = `${kind}.${value}`;
  const label = hasKey(key) ? t(key) : value;
  return (
    <span className={`status ${tone}`} data-value={value}>
      <span aria-hidden="true">{ICON[tone]}</span>
      {label}
    </span>
  );
}

export function ErrorBanner({ error, onRetry }: { error: unknown; onRetry?: () => void }) {
  const { t } = useI18n();
  const api = error instanceof ApiError ? error : null;
  const msg =
    api?.code === "RASTER_PAGE_LIMIT" ? t("state.rasterPageLimit") :
    api?.code === "MINERU_MEMORY_PRESSURE" ? t("state.mineruPressure") :
    api?.code === "STORAGE_PRESSURE" ? t("state.storagePressure") :
    api?.status === 403 ? t("state.forbidden") : api?.status === 404 ? t("state.notFound") : t("state.error");
  return (
    <div className="banner err" role="alert">
      <strong>{msg}</strong> {api ? <code>{api.code}</code> : null}
      {api?.requestId ? <RequestId id={api.requestId} /> : null}
      {onRetry ? (
        <button type="button" className="link" onClick={onRetry} style={{ marginLeft: 8 }}>
          {t("state.retry")}
        </button>
      ) : null}
    </div>
  );
}

export function RequestId({ id, label }: { id: string; label?:string }) {
  const { t } = useI18n();
  const [done, setDone] = useState(false);
  return (
    <span className="meta" style={{ marginLeft: 8 }}>
      {label ?? t("state.requestId")} <code>{id}</code>{" "}
      <button
        type="button"
        className="link"
        onClick={() => void navigator.clipboard?.writeText(id).then(() => setDone(true))}
      >
        {done ? t("state.copied") : t("state.copy")}
      </button>
    </span>
  );
}

export function Loading() {
  const { t } = useI18n();
  return (
    <div className="empty" role="status" aria-live="polite">
      {t("state.loading")}
    </div>
  );
}

export function Empty({ children }: { children?: ReactNode }) {
  const { t } = useI18n();
  return <div className="empty">{children ?? t("state.empty")}</div>;
}

export interface Async<T> {
  data: T | null;
  error: unknown;
  loading: boolean;
  reload: () => void;
  set: (v: T) => void;
}

/** Load with an abort signal; results from superseded requests are dropped (stale-response guard). */
export function useAsync<T>(fn: (signal: AbortSignal) => Promise<T>, deps: unknown[]): Async<T> {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [loading, setLoading] = useState(true);
  const [tick, setTick] = useState(0);
  const epoch = useRef(0);
  useEffect(() => {
    const mine = ++epoch.current;
    const ctl = new AbortController();
    setLoading(true);
    setError(null);
    fn(ctl.signal).then(
      (v) => {
        if (mine === epoch.current) {
          setData(v);
          setLoading(false);
        }
      },
      (e: unknown) => {
        if (mine === epoch.current && !(e instanceof DOMException && e.name === "AbortError")) {
          setError(e);
          setLoading(false);
        }
      },
    );
    return () => ctl.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, tick]);
  const reload = useCallback(() => setTick((n) => n + 1), []);
  return { data, error, loading, reload, set: setData };
}

export function Confirm({
  open,
  message,
  onConfirm,
  onClose,
}: {
  open: boolean;
  message: string;
  onConfirm: () => void;
  onClose: () => void;
}) {
  const { t } = useI18n();
  const ref = useRef<HTMLDialogElement>(null);
  const opener = useRef<Element | null>(null);
  useEffect(() => {
    const d = ref.current;
    if (!d) return;
    if (open && !d.open) {
      opener.current = document.activeElement;
      d.showModal();
    } else if (!open && d.open) {
      d.close();
      (opener.current as HTMLElement | null)?.focus?.();
    }
  }, [open]);
  return (
    <dialog ref={ref} onClose={onClose} aria-label={t("common.confirm")}>
      <p>{message}</p>
      <div className="toolbar">
        <span className="spacer" />
        <button type="button" onClick={onClose}>
          {t("common.cancel")}
        </button>
        <button
          type="button"
          className="primary"
          onClick={() => {
            onConfirm();
            onClose();
          }}
        >
          {t("common.confirm")}
        </button>
      </div>
    </dialog>
  );
}

export function Value({ v }: { v: string | number | null | undefined }) {
  const { t } = useI18n();
  if (v === null || v === undefined || v === "") return <span className="meta">{t("common.null")}</span>;
  return <>{v}</>;
}
