import { lazy, Suspense, useEffect, useRef, useState, type FormEvent } from "react";

import { ApiError, sessionGeneration } from "./api/client";
import { BrandMark, Icon, type IconName } from "./components/Icon";
import { ErrorBanner, Loading } from "./components/common";
import { useI18n } from "./i18n";
import type { MessageKey } from "./i18n/messages";
import { href, useRoute, type Route } from "./router";
import { WorkbookLocator } from "./components/WorkbookLocator";
import { savedBatches } from "./components/rereadCheckpoint";
import { useSession } from "./session";

const Overview = lazy(() => import("./pages/Overview"));
const Upload = lazy(() => import("./pages/Upload"));
const Jobs = lazy(() => import("./pages/Jobs"));
const Workbench = lazy(() => import("./pages/Workbench"));
const ContractReferences = lazy(() => import("./pages/ContractReferences"));
const BatchReviews = lazy(() => import("./pages/BatchReviews"));
const Reviews = lazy(() => import("./pages/Reviews"));
const Schemas = lazy(() => import("./pages/Schemas"));
const GraphInspector = lazy(() => import("./pages/GraphInspector"));
const Admin = lazy(() => import("./pages/Admin"));
const Benchmarks = lazy(() => import("./pages/Benchmarks"));

const NAV: { route: Route; key: MessageKey; icon: IconName; perm?: string }[] = [
  { route: { name: "overview" }, key: "nav.overview", icon: "overview" },
  { route: { name: "upload" }, key: "nav.upload", icon: "upload", perm: "jobs:create" },
  { route: { name: "jobs" }, key: "nav.jobs", icon: "jobs" },
  { route: { name: "reviews" }, key: "nav.reviews", icon: "reviews", perm: "reviews:read" },
  { route: { name: "schemas" }, key: "nav.schemas", icon: "schemas" },
  { route: { name: "benchmarks" }, key: "nav.benchmarks", icon: "benchmarks", perm: "benchmarks:read" },
  { route: { name: "admin" }, key: "nav.admin", icon: "admin", perm: "skills:read" },
];

function Login() {
  const { t, locale } = useI18n();
  const { login, ended } = useSession();
  const [key, setKey] = useState("");
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      setKey("");
      await login(key);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };
  return (
    <main className="login-layout" id="main">
      <section className="login-story">
        <div className="login-brand"><BrandMark /><strong>OmniOCR<span>Hub</span></strong></div>
        <div><p className="eyebrow">{t("shell.loginTag")}</p><h1>{t("shell.loginIntro")}</h1><p>{t("shell.loginBody")}</p></div>
        <div className="login-proof"><Icon name="shield" /><span>{t("shell.private")}</span></div>
      </section>
      <section className="login-form panel"><div className="eyebrow">OMNIOCR HUB <span className="preview-badge">{t("shell.preview")}</span></div>
      {ended ? (
        <div className="banner warn" role="status">
          {t("auth.revoked")}
        </div>
      ) : null}
      <form onSubmit={(e) => void submit(e)}>
        <h2>{t("auth.title")}</h2>
        <label htmlFor="api-key">{t("auth.key")}</label>
        <input
          id="api-key"
          disabled={busy}
          type="password"
          autoComplete="off"
          value={key}
          onChange={(e) => setKey(e.target.value)}
          style={{ width: "100%" }}
          required
        />
        <p className="meta">{t("auth.keyHelp")}</p>
        <details className="login-help">
          <summary>{t("auth.getKey")}</summary>
          <p>{t("auth.localInit")}</p>
          <code>omniocr workspace init</code>
          <p>{t("auth.useKeyFile")}</p>
        </details>
        {error ? (
          error instanceof ApiError && error.status === 401 ? (
            <div className="banner err" role="alert">
              {t("auth.invalid")}
            </div>
          ) : (
            <ErrorBanner error={error} />
          )
        ) : null}
        <button type="submit" className="primary" disabled={busy || !key.trim()}>
          {t("auth.submit")}
        </button>
      </form>
      <a href={`/app/demo/index.html?lang=${locale}`} target="_blank" rel="noopener noreferrer">{t("shell.demo")}</a>
      </section>
    </main>
  );
}

function crumbs(route: Route): string {
  switch (route.name) {
    case "workbench":
      return route.jobId;
    case "graph":
      return route.documentId;
    default:
      return "";
  }
}

export function App() {
  const { t, toggle } = useI18n();
  const { me, logout, can } = useSession();
  const route = useRoute();
  const [collapsed, setCollapsed] = useState(false);
  const [comfortable, setComfortable] = useState(false);
  const [query, setQuery] = useState("");
  const [hasUploadQueue, setHasUploadQueue] = useState(false);
  const dialog = useRef<HTMLDialogElement>(null);
  const opener = useRef<HTMLElement | null>(null);
  const search = useRef<HTMLInputElement>(null);
  const openCommand = () => {
    if (!me || dialog.current?.open) return;
    opener.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    setQuery("");
    dialog.current?.showModal();
    search.current?.focus();
  };
  const closeCommand = () => {
    dialog.current?.close();
    opener.current?.focus();
  };
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        openCommand();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [me]);
  useEffect(() => { dialog.current?.close(); }, [route.name, me]);
  if (!me) return <Login />;
  const active = route.name === "references" || route.name === "workbench" || route.name === "graph" ? "jobs" : route.name;
  const flush = route.name === "workbench";
  const visible = NAV.filter((n) => !n.perm || can(n.perm));
  const current = NAV.find((n) => n.route.name === active);
  const groups = [
    { label: "shell.workspaceNav", items: visible.filter((n) => ["overview", "upload", "jobs", "reviews"].includes(n.route.name)) },
    { label: "shell.analyzeNav", items: visible.filter((n) => ["schemas", "benchmarks"].includes(n.route.name)) },
    { label: "shell.systemNav", items: visible.filter((n) => n.route.name === "admin") },
  ] as const;
  return (
    <div className={`shell${collapsed ? " nav-collapsed" : ""}`} data-density={comfortable ? "comfortable" : "compact"}>
      <a className="skip" href="#main">{t("app.skip")}</a>
      <header className="topbar">
        <button className="icon-button nav-toggle" type="button" aria-label={collapsed ? t("nav.expand") : t("nav.collapse")} aria-expanded={!collapsed} onClick={() => setCollapsed((c) => !c)}><Icon name="menu" /></button>
        <div className="breadcrumb"><span className="workspace-label">{t("shell.workspace")}</span><span className="workspace-id mono" title={me.workspace_id}>{me.workspace_id}</span><Icon name="chevron" size={13} /><strong>{current ? t(current.key) : t("nav.overview")}</strong>{crumbs(route) ? <span className="crumb-object mono" title={crumbs(route)}>{crumbs(route)}</span> : null}</div>
        <div className="topbar-actions">
          <button className="command-trigger" type="button" onClick={openCommand}><Icon name="search" size={16}/><span>{t("shell.command")}</span><kbd>⌘ K</kbd></button>
          <button className="density-toggle icon-button" type="button" aria-label={comfortable ? t("shell.compact") : t("shell.comfortable")} aria-pressed={comfortable} onClick={() => setComfortable((c) => !c)}><Icon name="layers" size={16}/></button>
          <button className="locale-button" type="button" onClick={toggle} lang={t("lang.switch") === "English" ? "en" : "zh-CN"}>{t("lang.switch")}</button>
          <span className="user-avatar" title={me.roles.join(", ")} aria-label={`${t("shell.role")}: ${me.roles.join(", ")}`}>{me.roles[0]?.slice(0, 1).toUpperCase() ?? "U"}</span>
          <button type="button" className="icon-button" title={t("auth.logout")} aria-label={t("auth.logout")} onClick={logout}><Icon name="logout" size={17}/></button>
        </div>
      </header>
      <nav className={`nav${collapsed ? " collapsed" : ""}`} aria-label={t("app.name")}>
        <a className="nav-brand" href={href({ name: "overview" })} aria-label={t("app.name")}><BrandMark /><span className="label">OmniOCR <b>Hub</b><small>DOCUMENT INTELLIGENCE</small></span></a>
        {groups.map((group) => group.items.length ? <div className="nav-group" key={group.label}><p className="nav-heading">{t(group.label)}</p>{group.items.map((n) => <a key={n.key} title={t(n.key)} href={href(n.route)} aria-current={active === n.route.name ? "page" : undefined}><span className="icon"><Icon name={n.icon}/></span><span className="label">{t(n.key)}</span>{active === n.route.name ? <span className="active-dot" /> : null}</a>)}</div> : null)}
        <div className="nav-footer"><div className="nav-foot-mark"><Icon name="shield" size={16}/><span className="label">{t("shell.private")}</span></div><span className="preview-badge">{t("shell.preview")}</span><a className="meta label" href="/app/assets/THIRD_PARTY.txt" target="_blank" rel="noopener noreferrer">{t("shell.notices")} ↗</a></div>
      </nav>
      <main id="main" className={`main${flush ? " flush" : ""}`} tabIndex={-1}>
        {(route.name==="upload"||route.name==="overview"||(route.name==="jobs"&&!route.batchId))&&
          can("jobs:create")&&can("jobs:read")&&can("trace:read")&&can("evidence:sensitive")&&
          savedBatches(me).map(batchId=><p key={batchId} className="banner info">
            <a href={href({name:"jobs",batchId})}>{t("multi.reopen")} · {batchId.slice(-8)} ↗</a>
          </p>)}
        {can("jobs:read") && can("evidence:sensitive") &&
          <div hidden={route.name!=="jobs"}><WorkbookLocator key={sessionGeneration()}/></div>}
        <Suspense fallback={<Loading />}>
          {route.name === "overview" && <Overview />}
          {route.name === "upload" && !can("jobs:create") && <p role="alert">{t("state.forbidden")}</p>}
          {can("jobs:create") && (route.name === "upload" || hasUploadQueue) &&
            <div hidden={route.name !== "upload"}><Upload key={sessionGeneration()} onQueueChange={setHasUploadQueue} visible={route.name === "upload"}/></div>}
          {route.name === "references" && (can("evidence:sensitive")
            ? <ContractReferences key={route.batchId} batchId={route.batchId}/> : <p role="alert">{t("state.forbidden")}</p>)}
          {route.name === "jobs" && <Jobs key={route.batchId??"jobs"} batchId={route.batchId} check={route.check}/>}
          {route.name === "workbench" && <Workbench key={href(route)} jobId={route.jobId} initialTab={route.tab} initialReview={route.reviewId} initialCompare={route.compare} initialFocus={route.focus} initialField={route.field} initialSource={route.source} />}
          {route.name === "reviews" && (route.batchId ? <BatchReviews key={route.batchId} batchId={route.batchId}/> : <Reviews />)}
          {route.name === "schemas" && <Schemas />}
          {route.name === "graph" && <GraphInspector key={route.documentId} documentId={route.documentId} />}
          {route.name === "admin" && <Admin />}
          {route.name === "benchmarks" && <Benchmarks />}
        </Suspense>
      </main>
      <dialog className="command-dialog" ref={dialog} aria-label={t("shell.command")} onCancel={() => opener.current?.focus()}>
        <div className="command-input"><Icon name="search"/><input type="search" ref={search} aria-label={t("shell.command")} placeholder={t("shell.commandHint")} value={query} onChange={(e) => setQuery(e.target.value)} /><button className="icon-button" type="button" aria-label={t("shell.close")} onClick={closeCommand}><Icon name="close"/></button></div>
        <div className="command-links">{visible.filter((n) => t(n.key).toLocaleLowerCase().includes(query.toLocaleLowerCase())).map((n) => <a key={n.key} href={href(n.route)} onClick={closeCommand}><Icon name={n.icon}/><span>{t(n.key)}</span><Icon name="arrow" size={15}/></a>)}</div>
        <p className="meta">{t("shell.commandHelp")}</p>
      </dialog>
    </div>
  );
}
