"""HTTP API v1."""

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
import threading
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, File, Form, Header, Query, Request, Response, UploadFile
from fastapi import Path as Path_
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import and_, func, or_, select, true
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeout
from sqlalchemy.orm import aliased

from omniocr import __version__
from omniocr.agent_runtime.skill_releases import SkillReleaseService
from omniocr.agent_runtime.stops import stop_reason
from omniocr.api import benchmarks as benchmarks_api
from omniocr.api import enterprise as enterprise_api
from omniocr.api import evidence as ev_api
from omniocr.api import governance as governance_api
from omniocr.api import graph as graph_api
from omniocr.api import operations as ops_api
from omniocr.api import references as references_api
from omniocr.api import review as review_api
from omniocr.api import schemas as schemas_api
from omniocr.api import webapp as web_api
from omniocr.api.errors import ApiError, database_unavailable, install, not_found
from omniocr.api.source_search import SourceQuery, find_sources
from omniocr.app_context import AppContext
from omniocr.config import REPO_ROOT
from omniocr.domain.first_read import LOCAL_OCR_PATTERN, is_local_ocr_id
from omniocr.domain.ids import TenantScope
from omniocr.domain.script import LanguagePatch
from omniocr.domain.states import JobStatus, ReviewStatus
from omniocr.engines.contract_glm import ContractGLM
from omniocr.engines.glm import GLMProvider
from omniocr.engines.mineru import MinerUProvider
from omniocr.engines.mineru4 import MinerU4
from omniocr.engines.tesseract import TesseractCliProvider
from omniocr.evaluation.arena import BenchmarkStore
from omniocr.exports.projection import ParseProjection, project
from omniocr.exports.service import ExportService
from omniocr.grounding.crossing_lines import crossing_lines
from omniocr.identity.oidc import SESSION_COOKIE, OidcService, SsoError, load_oidc
from omniocr.identity.service import AuthError, IdentityService, authorize
from omniocr.identity.workspaces import WorkspaceService
from omniocr.intake import lifecycle
from omniocr.intake.retention import delete_document, document_live
from omniocr.intake.service import upload_batch_id
from omniocr.memory.cases import CaseService
from omniocr.memory.service import MemoryService
from omniocr.observability.deadletter import RerunRefused, dead_letters, local_ocr_targets, rerun
from omniocr.observability.denials import verified_stops
from omniocr.observability.logs import event as log_event
from omniocr.observability.metrics import REGISTRY, tenant_metrics
from omniocr.observability.replay import trace_replay
from omniocr.observability.trace import build_trace, job_progress, ordered_job_items
from omniocr.operations.page_turns import PageTurns
from omniocr.operations.service import OperationsService
from omniocr.pipeline.queue import budget_outstanding, cancel_job
from omniocr.relations.store import GraphStore
from omniocr.repair.projection import summary as repair_summary
from omniocr.review.batch import (
    Focus,
    Kind,
    Queue,
    _amount_alert,
    _current_review,
    _pending_review,
    _source_conflict,
    batch_queue,
)
from omniocr.review.handoff import OPEN, ReviewService, apply_decisions, revision_decisions
from omniocr.review.number_index import index_document_numbers
from omniocr.review.snapshot import review_snapshot
from omniocr.storage.current import current_results, rerun_bases
from omniocr.storage.models import (
    Artifact,
    AuditEvent,
    Document,
    ExportRow,
    Job,
    JobEvent,
    ReviewItem,
    RevisionRow,
    WorkItem,
)
from omniocr.storage.repo import Repo

SAFE_MEDIA = {
    "application/pdf",
    "image/png",
    "image/jpeg",
    "image/tiff",
    "image/webp",
    "image/bmp",
    "application/json",
    "text/markdown; charset=utf-8",
    "text/csv; charset=utf-8",
    "application/zip",
    "text/tab-separated-values",
    "text/plain; charset=utf-8",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/x-ndjson",
}
STREAM_TOKEN_TTL = 300


class BatchRecoveryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    recovery_batch: str = Field(pattern=r"^batch_[0-9a-f]{32}$")


class UploadResolution(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    batch_key: str = Field(pattern=r"^[a-zA-Z0-9_-]{16,80}$")
    keys: list[Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-]{1,200}$")]] = Field(min_length=1, max_length=20)


class UploadReceiptBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    batch_key: str = Field(pattern=r"^[a-zA-Z0-9_-]{16,80}$")
    keys: list[Annotated[str, Field(pattern=r"^web-upload-[a-f0-9]{24}$")]] = Field(
        min_length=1, max_length=20
    )


class LocalOCRBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    engine: str = Field(pattern=LOCAL_OCR_PATTERN)


class DeskewBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    enabled: bool
    scan_recovery: bool = False


class HoldBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    hold: bool
    reason: str | None = Field(default=None, max_length=200)


class ExportFormatRequest(BaseModel):
    format: str = Field(pattern=r"^(json|markdown|evidence|csv|zip|searchable_pdf|txt|html|xlsx|jsonl)$")


class ExportRequest(ExportFormatRequest):
    revision: int | None = Field(default=None, ge=1)


class BatchExportRequest(ExportFormatRequest):
    review_snapshots: (
        dict[
            Annotated[str, Field(min_length=1, max_length=64)],
            Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")],
        ]
        | None
    ) = Field(default=None, max_length=20)
    require_latest: bool = Field(default=False, strict=True)
    workbook_locale: Literal["zh-CN", "en"] | None = None
    include_table_cells: bool = Field(default=False, strict=True)
    include_ocr_conflicts: bool = Field(default=False, strict=True)
    job_ids: list[Annotated[str, Field(min_length=1, max_length=64)]] = Field(min_length=1, max_length=20)


def _stream_secret() -> bytes:
    return os.environ.get("OMNIOCR_STREAM_SECRET", "dev-only-stream-secret").encode()


CREDENTIAL_RECHECK_S = 5.0


def sse_replay_window() -> int:
    return int(os.environ.get("OMNIOCR_SSE_REPLAY_WINDOW", "1000"))


def make_stream_token(scope: TenantScope, job_id: str, now: float | None = None) -> str:
    body = {
        "t": scope.tenant_id,
        "w": scope.workspace_id,
        "p": scope.principal_id,
        "r": sorted(scope.roles),
        "k": scope.credential_id,
        "j": job_id,
        "e": int((now or time.time()) + STREAM_TOKEN_TTL),
    }
    raw = base64.urlsafe_b64encode(json.dumps(body, sort_keys=True).encode()).decode().rstrip("=")
    sig = hmac.new(_stream_secret(), raw.encode(), hashlib.sha256).hexdigest()
    return f"{raw}.{sig}"


def read_stream_token(token: str, job_id: str) -> TenantScope:
    try:
        raw, sig = token.rsplit(".", 1)
    except ValueError as exc:
        raise AuthError("invalid credentials") from exc
    if not hmac.compare_digest(sig, hmac.new(_stream_secret(), raw.encode(), hashlib.sha256).hexdigest()):
        raise AuthError("invalid credentials")
    body = json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))
    if body["j"] != job_id or body["e"] < time.time():
        raise AuthError("invalid credentials")
    return TenantScope(body["t"], body["w"], body["p"], frozenset(body["r"]), body.get("k"))


class WorkerPool:
    def __init__(
        self, ctx: AppContext, size: int, gate: lifecycle.RecoveryGate, stop: threading.Event
    ) -> None:
        self.gate = gate
        self.ctx = ctx
        self.size = size
        self.stop = stop
        self.threads: list[threading.Thread] = []

    def start(self) -> None:
        for i in range(self.size):
            t = threading.Thread(target=self._loop, args=(i,), name=f"omniocr-worker-{i}", daemon=True)
            t.start()
            self.threads.append(t)

    def _loop(self, i: int) -> None:
        runner = self.ctx.runner(owner=f"api-worker-{os.getpid()}-{i}")
        last_dog = 0.0
        while not self.stop.is_set():
            try:
                if self.gate.blocked():
                    self.stop.wait(1.0)
                    continue
                if time.monotonic() - last_dog > 10 and i == 0:
                    runner.q.watchdog()
                    runner.q.sweep()
                    last_dog = time.monotonic()
                if not runner.run_once():
                    self.stop.wait(0.2)
            except Exception:  # noqa: BLE001 - keep the worker alive; the item lease will expire and be retried
                self.stop.wait(1.0)

    def shutdown(self) -> None:
        self.stop.set()
        for t in self.threads:
            t.join(timeout=10)


REQUEST_LOG = logging.getLogger("omniocr.api.requests")


def create_app(
    ctx: AppContext,
    *,
    start_workers: bool = False,
    oidc: OidcService | None = None,
    draining: threading.Event | None = None,
) -> FastAPI:
    identity = IdentityService(ctx.db)
    oidc = oidc if oidc is not None else load_oidc(ctx.db, REPO_ROOT)
    exports = ExportService(ctx.db, ctx.store)
    ledger = lifecycle.DeletionLedger(lifecycle.ledger_path(ctx.var_dir))
    gate = lifecycle.RecoveryGate(ctx.db, ledger)
    pool = WorkerPool(ctx, ctx.profile.concurrency.worker_count(), gate, draining or threading.Event())

    def require_restored(request: Request) -> None:
        if request.url.path in {"/api/v1/health", "/api/v1/health/ready"}:
            return
        if reason := gate.blocked():
            raise ApiError(503, reason, "deletion ledger not applied to this database", retryable=True)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        if start_workers:
            pool.start()
        yield
        if start_workers:
            pool.shutdown()

    app = FastAPI(
        dependencies=[Depends(require_restored)],
        title="OmniOCR-Hub",
        version=__version__,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
    )
    install(app)

    @app.middleware("http")
    async def _request_id(request: Request, call_next):  # type: ignore[no-untyped-def]
        request.state.request_id = f"req_{uuid.uuid4().hex[:16]}"
        t0 = time.monotonic()
        resp: Response = await call_next(request)
        route = request.scope.get("route")
        log_event(
            REQUEST_LOG,
            "http_request",
            logging.WARNING if resp.status_code >= 500 else logging.INFO,
            request_id=request.state.request_id,
            method=request.method,
            route=getattr(route, "path", "unmatched"),
            http_status=resp.status_code,
            duration_ms=int((time.monotonic() - t0) * 1000),
        )
        resp.headers["X-Request-ID"] = request.state.request_id
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers.setdefault("Cache-Control", "no-store")
        resp.headers["Referrer-Policy"] = "no-referrer"
        return resp

    def principal(request: Request, authorization: Annotated[str | None, Header()] = None) -> TenantScope:
        if authorization and authorization.startswith("Bearer "):
            return identity.authenticate(authorization.removeprefix("Bearer ").strip())
        cookie = request.cookies.get(SESSION_COOKIE)
        if cookie and oidc is not None:
            try:
                return oidc.authenticate(cookie, request.method, request.headers.get("X-CSRF-Token"))
            except SsoError as exc:
                raise ApiError(exc.status, exc.code, exc.detail or exc.code) from exc
        raise AuthError("invalid credentials")

    def credential_active(scope: TenantScope) -> bool:
        if scope.credential_id and scope.credential_id.startswith("sso:"):
            return oidc is not None and oidc.active(scope)
        return identity.credential_active(scope)

    Scope = Annotated[TenantScope, Depends(principal)]

    def job_or_404(s: Any, scope: TenantScope, job_id: str) -> Job:
        job = Repo(s, scope).get(Job, job_id)
        if job is None or not document_live(s, scope.tenant_id, job.document_id):
            raise not_found()
        return job

    live_docs = select(Document.id).where(Document.deleted_at.is_(None))
    schemas_api.register(app, ctx.intake.schemas, Scope)
    graph_api.register(app, GraphStore(ctx.db), Scope)
    review_api.register(app, ReviewService(ctx.db, ctx.store), Scope)
    references_api.register(app, ctx.db, Scope)
    ops_api.register(app, OperationsService(ctx), Scope)
    enterprise_api.register(app, WorkspaceService(ctx.db, ctx.profile), oidc, Scope)
    web_api.register(app, Scope)
    benchmarks_api.register(app, BenchmarkStore(ctx.var_dir / "benchmarks"), Scope)
    governance_api.register(
        app,
        ctx.db,
        MemoryService(ctx.db, ctx.var_dir),
        SkillReleaseService(ctx.db, ctx.skills),
        CaseService(ctx.db),
        Scope,
    )

    # ---------------------------------------------------------------- health / engines

    @app.get("/api/v1/health")
    def health() -> dict[str, Any]:
        return {"status": "ok", "version": __version__}

    @app.get("/api/v1/health/ready")
    def ready() -> dict[str, Any]:
        with ctx.db.system_session() as s:
            s.execute(select(1))
        st = lifecycle.ledger_status(ctx.db, ledger)
        if not st["ready"]:
            raise ApiError(503, st["reason"], "deletion ledger not applied to this database", retryable=True)
        return {"status": "ready", "profile": ctx.profile.name, "scope": ctx.profile.scope.value}

    @app.get("/api/v1/metrics")
    def metrics(scope: Scope) -> dict[str, Any]:
        authorize(scope, "trace:read")
        assert ctx.breakers is not None
        with ctx.db.tenant_session(scope) as s:
            gauges = tenant_metrics(
                s,
                scope.tenant_id,
                ctx.profile.concurrency.max_active_jobs_per_tenant,
                ctx.breakers.states(),
            )
        return gauges | {"series": REGISTRY.snapshot(scope.tenant_id), "series_evicted": REGISTRY.evicted}

    @app.get("/api/v1/engines")
    def engines(scope: Scope) -> dict[str, Any]:
        # Only local configuration checks. A registry read must never probe an endpoint.
        def loaded(eid: str) -> bool:
            provider = ctx.providers.get(eid)
            if isinstance(provider, (MinerUProvider, GLMProvider)):
                return provider.active()
            from omniocr.engines.custom import LocalChatOCR

            if isinstance(provider, LocalChatOCR):
                return provider.health().state.value == "configured"
            if isinstance(provider, TesseractCliProvider) or (eid == "E10" and provider is not None):
                return provider.health().state.value == "ready"
            return provider is not None

        from omniocr.intake.office import executable

        return {
            **({"office_conversion": True} if executable() else {}),
            "engines": [
                {
                    "id": e.id,
                    "name": e.name,
                    "kind": e.kind.value,
                    "status": e.status.value,
                    "capabilities": e.capabilities,
                    "dispatchable": e.dispatchable,
                    "enabled_in_profile": e.id in ctx.profile.engines,
                    "provider_loaded": loaded(e.id),
                    **({"page_parallelism": 2} if ctx.intake.supports_page_pairs(e.id) else {}),
                    **(
                        {"memory_ready": local.memory_ready()}
                        if isinstance((local := ctx.providers.get(e.id)), MinerU4)
                        else {}
                    ),
                    **(
                        {"input_scope": "local_raster"}
                        if e.id == "E01" and e.kind.value == "local_cli"
                        else {}
                    ),
                    **({"scan_options": ctx.intake.supports_scan([e.id])} if is_local_ocr_id(e.id) else {}),
                    **(
                        {
                            "input_scope": "pinned_pdf_pages",
                            "pinned_dpi": provider.grant.dpi,
                            **({"mixed_pages": True} if provider.grant.whole_pages else {}),
                            "price_bands": provider.grant.price_bands,
                            "date_bands": provider.grant.date_bands,
                        }
                        if isinstance((provider := ctx.providers.get(e.id)), ContractGLM)
                        else {}
                    ),
                    "default": ctx.profile.engines[:1] == [e.id],
                }
                for e in ctx.registry.engines
            ],
            "deepseek": [
                {"id": d.id, "capability": d.capability, "status": d.status.value}
                for d in ctx.registry.deepseek
            ],
        }

    # ---------------------------------------------------------------- jobs

    @app.post("/api/v1/jobs", status_code=202)
    def create_job(
        scope: Scope,
        response: Response,
        file: Annotated[UploadFile, File()],
        batch_key: Annotated[str | None, Form(max_length=80)] = None,
        options: Annotated[str | None, Form()] = None,
        idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    ) -> dict[str, Any]:
        try:
            opts = json.loads(options) if options else None
        except json.JSONDecodeError as exc:
            raise ApiError(422, "INVALID_OPTIONS", "options must be JSON") from exc
        if opts is not None and not isinstance(opts, dict):
            raise ApiError(422, "INVALID_OPTIONS", "options must be an object")
        res = ctx.intake.submit(
            scope, file.filename or "upload", file.file, idempotency_key, opts, batch_key=batch_key
        )
        if res.replayed:
            response.status_code = 200
        response.headers["Location"] = f"/api/v1/jobs/{res.job_id}"
        return {
            "job_id": res.job_id,
            "document_id": res.document_id,
            "replayed": res.replayed,
            **({"batch_id": res.batch_id} if res.batch_id else {}),
            "status_url": f"/api/v1/jobs/{res.job_id}",
        }

    @app.post("/api/v1/batches/resolve-uploads")
    def resolve_uploads(scope: Scope, body: UploadResolution, response: Response) -> dict[str, Any]:
        """Read receipts by position. Keep request keys out of URLs and responses."""
        authorize(scope, "jobs:create")
        authorize(scope, "jobs:read")
        if len(set(body.keys)) != len(body.keys):
            raise ApiError(422, "DUPLICATE_UPLOAD_KEY", "each slot requires a distinct key")
        batch_id = upload_batch_id(scope, body.batch_key)
        with ctx.db.tenant_session(scope) as s:
            stmt = (
                Repo(s, scope)
                .select(Job)
                .join(
                    Document,
                    and_(
                        Document.id == Job.document_id,
                        Document.workspace_id == Job.workspace_id,
                        Document.tenant_id == Job.tenant_id,
                    ),
                )
                .where(
                    Document.batch_id == batch_id,
                    Job.created_by == scope.principal_id,
                    Job.idempotency_key.in_(body.keys),
                )
                .with_only_columns(Job.idempotency_key, Job.id, Job.document_id, Document.deleted_at)
            )
            slots = {k: i for i, k in enumerate(body.keys)}
            received = []
            removed = []
            for key, job, document, deleted in s.execute(stmt):
                if deleted is None:
                    received.append({"index": slots[key], "job_id": job, "document_id": document})
                else:
                    removed.append(slots[key])
        response.headers["Cache-Control"] = "no-store"
        return {
            "batch_id": batch_id,
            "received": sorted(received, key=lambda item: item["index"]),
            "removed": sorted(removed),
        }

    @app.post("/api/v1/uploads/receipts")
    def upload_receipts(scope: Scope, body: UploadReceiptBody, response: Response) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        return ctx.intake.upload_receipts(scope, body.batch_key, body.keys)

    @app.get("/api/v1/jobs")
    def list_jobs(
        scope: Scope,
        status: Annotated[str | None, Query(pattern=r"^[a-z]+$")] = None,
        job_id: Annotated[list[str] | None, Query(max_length=20)] = None,
        batch_id: Annotated[str | None, Query(pattern=r"^batch_[0-9a-f]{32}$")] = None,
        batch_history: bool = False,
        document_id: Annotated[list[str] | None, Query(max_length=20)] = None,
        include_review_counts: bool = False,
        amount_review: Literal["pending", "second", "closed"] | None = None,
        pending_review_only: bool = False,
        source_conflicts_only: bool = False,
        include_progress: bool = False,
        include_steps: bool = False,
        q: Annotated[str | None, Query(max_length=256)] = None,
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
        cursor: Annotated[str | None, Query(max_length=200)] = None,
    ) -> dict[str, Any]:
        authorize(scope, "jobs:read")
        if include_review_counts or pending_review_only or source_conflicts_only or amount_review:
            authorize(scope, "reviews:read")
        with ctx.db.tenant_session(scope) as s:
            stmt = (
                Repo(s, scope)
                .select(Job)
                .join(
                    Document,
                    and_(
                        Document.id == Job.document_id,
                        Document.workspace_id == Job.workspace_id,
                        Document.tenant_id == Job.tenant_id,
                    ),
                )
                .where(Document.deleted_at.is_(None))
                .add_columns(Document.filename, Document.batch_id)
                .order_by(Job.created_at.desc(), Job.id.desc())
                .limit(limit + 1)
            )
            if document_id is not None:
                stmt = stmt.where(Document.id.in_(document_id))
            if batch_id is not None:
                stmt = stmt.where(Document.batch_id == batch_id)
                if not batch_history:
                    # Pick the latest run independently of status, cursor and search filters.
                    candidate = aliased(Job)
                    latest = (
                        select(candidate.id)
                        .where(
                            candidate.document_id == Document.id,
                            candidate.tenant_id == scope.tenant_id,
                            candidate.workspace_id == scope.workspace_id,
                        )
                        .order_by(candidate.created_at.desc(), candidate.id.desc())
                        .limit(1)
                        .correlate(Document)
                        .scalar_subquery()
                    )
                    stmt = stmt.where(Job.id == latest)
            amount_flag = _amount_alert(s.get_bind().dialect.name)
            second = ReviewItem.status == ReviewStatus.AWAITING_SECOND_REVIEW.value
            if amount_review:
                # Match before pagination. Unlike a page conflict, an amount can have several reasons.
                amounts = (
                    Repo(s, scope)
                    .select(ReviewItem)
                    .where(ReviewItem.job_id == Job.id, _current_review(), amount_flag)
                    .correlate(Job)
                )
                match amount_review:
                    case "closed":
                        # A file with any outstanding amount is not finished.
                        stmt = stmt.where(
                            amounts.exists(), ~amounts.where(ReviewItem.status.in_(OPEN)).exists()
                        )
                    case "second":
                        stmt = stmt.where(amounts.where(second).exists())
                    case "pending":
                        stmt = stmt.where(amounts.where(ReviewItem.status.in_(OPEN)).exists())
            if pending_review_only or source_conflicts_only:
                pending_item = (
                    Repo(s, scope)
                    .select(ReviewItem)
                    .where(
                        ReviewItem.job_id == Job.id,
                        _pending_review(),
                        _source_conflict() if source_conflicts_only else true(),
                    )
                    .correlate(Job)
                    .exists()
                )
                stmt = stmt.where(pending_item)
            if q and (term := q.strip()):
                filename = (
                    func.unicode_lower(Document.filename)
                    if s.get_bind().dialect.name == "sqlite"
                    else func.lower(Document.filename)
                )
                stmt = stmt.where(
                    or_(
                        filename.contains(term.lower(), autoescape=True),
                        *(
                            column.icontains(term, autoescape=True)
                            for column in (Job.id, Job.document_id, Job.error_code, Job.profile)
                        ),
                    )
                )
            if job_id is not None:
                stmt = stmt.where(Job.id.in_(job_id))
            if status:
                stmt = stmt.where(Job.status == status)
            if cursor:
                t, i = ops_api.decode_cursor(cursor)
                stmt = stmt.where(or_(Job.created_at < t, and_(Job.created_at == t, Job.id < i)))
            rows = list(s.execute(stmt))
            more = len(rows) > limit
            rows = rows[:limit]
            stops = verified_stops(s, (job for job, _, _ in rows))
            summaries = [
                _job_summary(job) | stops.get(job.id, {}) | {"filename": filename, "batch_id": group}
                for job, filename, group in rows
            ]
            if (include_progress or include_steps or include_review_counts) and summaries:
                refs = current_results(Repo(s, scope), {job.document_id for job, _, _ in rows})
                for item in summaries:
                    if ref := refs.get(item["document_id"]):
                        item["current_result"] = {"job_id": ref[0], "revision": ref[1]}
            if (include_progress or include_steps) and summaries:
                progress = job_progress(
                    s,
                    scope.tenant_id,
                    [job.id for job, _, _ in rows],
                    include_steps=include_steps,
                    include_comparison=not ev_api.hidden_kinds(scope),
                )
                for item in summaries:
                    item["progress"] = progress.get(item["job_id"])
                if not ev_api.hidden_kinds(scope):
                    # Read only fixed template metadata, never the full revision or OCR text.
                    ir = RevisionRow.ir
                    resolved = s.execute(
                        Repo(s, scope)
                        .select(RevisionRow)
                        .with_only_columns(
                            RevisionRow.job_id,
                            ir["orientation_summary"],
                            ir["language_summary"],
                            ir["deskew_summary"],
                            ir["split"]["source_revision"].as_integer(),
                            ir["split"]["ranges"],
                            ir["body_route"]["label"].as_string(),
                            ir["body_route"]["reason"].as_string(),
                            ir["template_route"]["label"].as_string(),
                            ir["template_route"]["reason"].as_string(),
                            ir["extraction"]["schema_pin"]["source"].as_string(),
                            ir["extraction"]["schema_pin"]["name"].as_string(),
                        )
                        .where(RevisionRow.job_id.in_([job.id for job, _, _ in rows]))
                    )
                    by_job = {entry["job_id"]: entry for entry in summaries}
                    if batch_id and include_steps:
                        for jid, parent_ref in rerun_bases(
                            Repo(s, scope), [job for job, _, _ in rows]
                        ).items():
                            by_job[jid]["rerun_base"] = parent_ref
                    for (
                        jid,
                        orientation,
                        languages,
                        deskew,
                        base,
                        ranges,
                        body_label,
                        body_reason,
                        label,
                        reason,
                        source,
                        name,
                    ) in resolved:
                        if deskew:
                            by_job[jid]["deskew_summary"] = deskew
                        if languages:
                            by_job[jid]["language_summary"] = languages
                        if orientation:
                            by_job[jid]["orientation_summary"] = orientation
                        if base and ranges:
                            by_job[jid]["record_summary"] = {
                                "source_revision": base,
                                "records": len(ranges),
                                "skipped": sum(not part["template"] for part in ranges),
                                "fields": sum(part["fields"] for part in ranges),
                            }
                        elif body_label or body_reason:
                            by_job[jid]["template_result"] = {"label": body_label, "reason": body_reason}
                        elif label or reason or source == "template":
                            by_job[jid]["template_result"] = {
                                "label": label or (name if source == "template" else None),
                                "reason": reason,
                            }
            if include_review_counts and summaries:
                count_rows = s.execute(
                    Repo(s, scope)
                    .select(ReviewItem)
                    .with_only_columns(
                        ReviewItem.job_id,
                        ReviewItem.revision,
                        func.count(ReviewItem.id),
                        func.sum(ReviewItem.version),
                        func.count(ReviewItem.id).filter(ReviewItem.status.in_(OPEN)),
                        func.count(ReviewItem.target.distinct()).filter(
                            ReviewItem.status.in_(OPEN), _source_conflict()
                        ),
                        func.count(ReviewItem.id).filter(amount_flag, ReviewItem.status.in_(OPEN)),
                        func.count(ReviewItem.id).filter(amount_flag, second),
                        func.count(ReviewItem.id).filter(amount_flag, ReviewItem.status.not_in(OPEN)),
                    )
                    .where(ReviewItem.job_id.in_([job.id for job, _, _ in rows]))
                    .group_by(ReviewItem.job_id, ReviewItem.revision)
                )
                counts = {(jid, rev): values for jid, rev, *values in count_rows}
                for item in summaries:
                    jid, rev = item["job_id"], item["result_revision"]
                    count, versions, total, pages, pending, waiting, closed = counts.get((jid, rev), [0] * 7)
                    if rev is not None:
                        item["review_snapshot"] = review_snapshot(
                            jid, rev, refs.get(item["document_id"]), count, versions
                        )
                    is_current = item.get("current_result", {}).get("job_id") == item["job_id"]
                    item["amount_review"] = (
                        {"pending": pending, "second": waiting, "closed": closed} if is_current else None
                    )
                    item["pending_reviews"] = total if is_current else None
                    item["pending_ocr_pages"] = pages if is_current else None
            return {
                "jobs": summaries,
                "next_cursor": ops_api.encode_cursor(rows[-1][0].created_at, rows[-1][0].id)
                if more
                else None,
            }

    @app.get("/api/v1/jobs/{job_id}")
    def get_job(scope: Scope, job_id: str) -> dict[str, Any]:
        authorize(scope, "jobs:read")
        with ctx.db.tenant_session(scope) as s:
            job = job_or_404(s, scope, job_id)
            document = Repo(s, scope).get(Document, job.document_id)
            if document is None:
                raise not_found()
            ref = current_results(Repo(s, scope), {job.document_id}).get(job.document_id)
            items = ordered_job_items(s, job.id)
            last = s.execute(select(func.max(JobEvent.seq)).where(JobEvent.job_id == job.id)).scalar() or 0
            return {
                **_job_summary(job),
                **verified_stops(s, [job]).get(job.id, {}),
                **({"current_result": {"job_id": ref[0], "revision": ref[1]}} if ref else {}),
                "batch_id": document.batch_id,
                "filename": document.filename,
                "nodes": [
                    {
                        "node_id": i.node_id,
                        "stage": i.stage,
                        "status": i.status,
                        "attempt": i.attempt,
                        "error_code": i.error_code,
                    }
                    for i in items
                ],
                "budget": {"limit_units": job.budget_units, "used_units": budget_outstanding(s, job.id)},
                "last_event_id": last,
            }

    @app.get("/api/v1/jobs/{job_id}/trace")
    def trace(
        scope: Scope, job_id: str, detail: Literal["summary", "operator"] = "summary"
    ) -> dict[str, Any]:
        """Structured run trace (FR-31.1): versions, digests, timings and coded events - never content."""
        authorize(scope, "trace:read" if detail == "operator" else "jobs:read")
        with ctx.db.tenant_session(scope) as s:
            return build_trace(
                s,
                job_or_404(s, scope, job_id),
                detail,
                include_read_gaps=not ev_api.hidden_kinds(scope),
                include_first_read=not ev_api.hidden_kinds(scope),
            )

    @app.post("/api/v1/jobs/{job_id}/trace/replay")
    def replay(scope: Scope, job_id: str) -> dict[str, Any]:
        """Read-only trace replay (FR-31.2): re-checks referenced evidence under current authorization."""
        authorize(scope, "trace:read")
        with ctx.db.tenant_session(scope) as s:
            job_or_404(s, scope, job_id)
        return trace_replay(ctx, scope, job_id)

    @app.get("/api/v1/dead-letters")
    def list_dead_letters(scope: Scope, limit: Annotated[int, Query(ge=1, le=200)] = 50) -> dict[str, Any]:
        """Failed tasks of this workspace by code only (FR-35.3); no payload, result or text."""
        return {"dead_letters": dead_letters(ctx, scope, limit)}

    @app.post("/api/v1/jobs/{job_id}/local-ocr", status_code=202)
    def change_local_engine(
        scope: Scope,
        job_id: str,
        response: Response,
        changes: LocalOCRBody,
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=200)],
    ) -> dict[str, Any]:
        """Create a revision from the same original using another local image OCR provider."""
        try:
            out = rerun(ctx, scope, job_id, idempotency_key, local_engine=changes.engine)
        except RerunRefused as exc:
            raise ApiError(409, exc.code, "unable to change local OCR engine") from exc
        if out["replayed"]:
            response.status_code = 200
        response.headers["Location"] = f"/api/v1/jobs/{out['job_id']}"
        return out

    @app.post("/api/v1/jobs/{job_id}/deskew", status_code=202)
    def change_deskew(
        scope: Scope,
        job_id: str,
        response: Response,
        changes: DeskewBody,
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=200)],
    ) -> dict[str, Any]:
        """Reprocess the latest CPU revision from the original file with or without deskew."""
        try:
            out = rerun(
                ctx,
                scope,
                job_id,
                idempotency_key,
                deskew=changes.enabled,
                scan_recovery=changes.scan_recovery,
            )
        except RerunRefused as exc:
            raise ApiError(409, exc.code, "unable to change deskew") from exc
        if out["replayed"]:
            response.status_code = 200
        response.headers["Location"] = f"/api/v1/jobs/{out['job_id']}"
        return out

    @app.post("/api/v1/jobs/{job_id}/page-languages", status_code=202)
    def correct_languages(
        scope: Scope,
        job_id: str,
        response: Response,
        changes: LanguagePatch,
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=200)],
    ) -> dict[str, Any]:
        """Apply explicit local OCR language overrides to a new revision of the original document."""
        try:
            out = rerun(ctx, scope, job_id, idempotency_key, language_patch=changes)
        except RerunRefused as exc:
            raise ApiError(409, exc.code, "unable to change the OCR language") from exc
        if out["replayed"]:
            response.status_code = 200
        response.headers["Location"] = f"/api/v1/jobs/{out['job_id']}"
        return out

    @app.post("/api/v1/jobs/{job_id}/page-turns", status_code=202)
    def correct_orientation(
        scope: Scope,
        job_id: str,
        response: Response,
        correction: PageTurns,
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=200)],
    ) -> dict[str, Any]:
        """Confirm preview turns on a completed job and OCR the original as a new revision."""
        try:
            out = rerun(ctx, scope, job_id, idempotency_key, correction=correction)
        except RerunRefused as exc:
            raise ApiError(409, exc.code, "unable to correct these pages") from exc
        if out["replayed"]:
            response.status_code = 200
        response.headers["Location"] = f"/api/v1/jobs/{out['job_id']}"
        return out

    @app.post("/api/v1/jobs/{job_id}/rerun", status_code=202)
    def rerun_job(
        scope: Scope,
        job_id: str,
        response: Response,
        recovery: BatchRecoveryRequest | None = None,
        idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
        template: Annotated[str | None, Query(max_length=64)] = None,
    ) -> dict[str, Any]:
        """Rerun a live source, or recover the latest unsuccessful attempt in a batch using a stable key."""
        try:
            out = rerun(
                ctx,
                scope,
                job_id,
                idempotency_key,
                template=template,
                recovery_batch=recovery.recovery_batch if recovery else None,
            )
        except RerunRefused as exc:
            raise ApiError(409, exc.code, "job cannot be rerun in its current state") from exc
        if out["replayed"]:
            response.status_code = 200
        response.headers["Location"] = f"/api/v1/jobs/{out['job_id']}"
        return out

    @app.get("/api/v1/jobs/{job_id}/repairs")
    def repairs(
        scope: Scope,
        job_id: str,
        detail: Literal["summary", "full"] = "full",
        attempt: Annotated[int | None, Query(ge=1)] = None,
    ) -> dict[str, Any]:
        """Machine repair attempts (FR-15.6) and the human review queue, reported separately."""
        authorize(scope, "jobs:read")
        with ctx.db.tenant_session(scope) as s:
            job = job_or_404(s, scope, job_id)
            query = select(WorkItem).where(
                WorkItem.job_id == job.id,
                WorkItem.node_id == "repair",
                WorkItem.status.in_(("succeeded", "partial")),
            )
            if attempt is not None:
                query = query.where(WorkItem.attempt == attempt)
            item = s.scalars(query.order_by(WorkItem.attempt.desc())).first()
            response: dict[str, Any] = {"job_id": job.id, "status": job.status, "machine": None}
            if detail == "full":
                authorize(scope, "reviews:read")
                reviews = s.scalars(
                    select(ReviewItem).where(ReviewItem.job_id == job.id).order_by(ReviewItem.id)
                )
                response["human_review_queue"] = [
                    {
                        "review_id": r.id,
                        "atom_id": r.atom_id,
                        "reason_codes": r.reason_codes,
                        "status": r.status,
                    }
                    for r in reviews
                ]
            if item is None or not item.result:
                return response
            out = item.result
            _, blob = ctx.store.read(Repo(s, scope), out["record_artifact_id"], include_hidden=True)
        record = json.loads(blob)
        hidden = ev_api.hidden_kinds(scope)
        if detail == "summary" or hidden:
            record = repair_summary(record, show_geometry=not hidden)
        response["machine"] = {
            **{key: record[key] for key in ("policy_version", "diagnoses", "attempts", "skipped_steps")},
            "exit_reason": out["exit_reason"],
            "repaired_revision_used": out.get("repaired_ir_artifact_id") is not None,
        }
        return response

    @app.post("/api/v1/jobs/{job_id}/cancel")
    def cancel(scope: Scope, job_id: str) -> dict[str, Any]:
        authorize(scope, "jobs:cancel")
        status = cancel_job(ctx.db, scope, job_id)
        return {
            "job_id": job_id,
            "status": status.value,
            "note": "external engine calls already in flight may still complete; their results are discarded",
        }

    @app.post("/api/v1/jobs/{job_id}/events/token")
    def stream_token(scope: Scope, job_id: str) -> dict[str, Any]:
        authorize(scope, "jobs:read")
        with ctx.db.tenant_session(scope) as s:
            job_or_404(s, scope, job_id)
        return {"token": make_stream_token(scope, job_id), "expires_in": STREAM_TOKEN_TTL}

    @app.get("/api/v1/jobs/{job_id}/events")
    async def events(
        request: Request,
        job_id: str,
        authorization: Annotated[str | None, Header()] = None,
        stream_token: Annotated[str | None, Query(max_length=2000)] = None,
        last_event_id: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
        after_seq: Annotated[int | None, Query(ge=0)] = None,
        max_seconds: Annotated[float, Query(ge=0.5, le=300)] = 60.0,
    ) -> StreamingResponse:
        scope = read_stream_token(stream_token, job_id) if stream_token else principal(request, authorization)
        if not credential_active(scope):
            raise AuthError("invalid credentials")
        authorize(scope, "jobs:read")
        with ctx.db.tenant_session(scope) as s:
            job_or_404(s, scope, job_id)
            latest = s.execute(select(func.max(JobEvent.seq)).where(JobEvent.job_id == job_id)).scalar() or 0
        try:
            after = int(last_event_id) if last_event_id else (after_seq or 0)
        except ValueError as exc:
            raise ApiError(400, "INVALID_EVENT_CURSOR", "Last-Event-ID must be an integer") from exc
        if after < 0 or after > latest or latest - after > sse_replay_window():
            raise ApiError(
                410,
                "EVENT_CURSOR_EXPIRED",
                "cursor is outside the replay window; fetch the job snapshot and resubscribe",
                details={"latest_event_id": latest, "snapshot_url": f"/api/v1/jobs/{job_id}"},
            )

        async def gen() -> AsyncIterator[bytes]:
            cursor = after
            deadline = time.monotonic() + max_seconds
            last_beat = time.monotonic()
            yield b"retry: 2000\n\n"
            last_auth = time.monotonic()
            # Stop before the ASGI server waits for open streams during shutdown.
            # EOF requests a reconnect. An end event would falsely imply a terminal job.
            while not pool.stop.is_set() and time.monotonic() < deadline:
                if await request.is_disconnected():
                    return
                try:
                    if gate.blocked():
                        yield b'event: error\ndata: {"code": "RESTORE_REQUIRED"}\n\n'
                        return
                    if time.monotonic() - last_auth > CREDENTIAL_RECHECK_S:
                        last_auth = time.monotonic()
                        if not credential_active(scope):
                            yield b'event: error\ndata: {"code": "CREDENTIAL_REVOKED"}\n\n'
                            return
                    with ctx.db.tenant_session(scope) as s:
                        rows = (
                            s.execute(
                                select(JobEvent)
                                .where(JobEvent.job_id == job_id, JobEvent.seq > cursor)
                                .order_by(JobEvent.seq)
                                .limit(200)
                            )
                            .scalars()
                            .all()
                        )
                        status = s.execute(select(Job.status).where(Job.id == job_id)).scalar_one()
                except (DBAPIError, PoolTimeout) as exc:
                    if not database_unavailable(exc):
                        raise
                    # Response headers have already been sent. Do not expose
                    # database diagnostics or advance the client's cursor.
                    yield b'event: error\ndata: {"code": "DATABASE_UNAVAILABLE"}\n\n'
                    return
                for ev in rows:
                    cursor = ev.seq
                    data = json.dumps(
                        {
                            "seq": ev.seq,
                            "kind": ev.kind,
                            "payload": ev.payload,
                            "at": ev.created_at.isoformat(),
                        },
                        ensure_ascii=False,
                    )
                    yield f"id: {ev.seq}\nevent: {ev.kind}\ndata: {data}\n\n".encode()
                if not rows and JobStatus(status).terminal:
                    yield b"event: end\ndata: {}\n\n"
                    return
                if time.monotonic() - last_beat > 15:
                    yield b": heartbeat\n\n"
                    last_beat = time.monotonic()
                await asyncio.sleep(0.25 if not rows else 0)

        return StreamingResponse(
            gen(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    @app.post("/api/v1/jobs/{job_id}/source-search")
    def source_search(scope: Scope, job_id: str, body: SourceQuery) -> dict[str, Any]:
        authorize(scope, "jobs:read")
        with ctx.db.tenant_session(scope) as s:
            job = job_or_404(s, scope, job_id)
            if job.result_revision != body.revision:
                raise not_found()
            rev = ev_api.load_revision(s, scope, job.document_id, body.revision)
            if rev.job_id != job.id or rev.purged_at is not None:
                raise not_found()
            bundle, _ = ev_api.scoped_bundle(scope, rev)
            return {
                "job_id": job.id,
                "document_id": job.document_id,
                "revision": rev.revision,
                **find_sources(
                    bundle["document"],
                    ev_api.page_count(s, scope, rev),
                    body.query,
                    body.offset,
                    mode=body.mode,
                ),
            }

    @app.get("/api/v1/jobs/{job_id}/result")
    def result(
        scope: Scope,
        job_id: str,
        view: Literal["extracted", "reviewed"] = "extracted",
        projection: Literal["full", "preview", "local_ocr"] = "full",
        recovery_key: Annotated[
            str | None, Header(alias="Idempotency-Key", min_length=1, max_length=200)
        ] = None,
    ) -> dict[str, Any]:
        authorize(scope, "jobs:read")
        with ctx.db.tenant_session(scope) as s:
            job = job_or_404(s, scope, job_id)
            if job.result_revision is None:
                raise ApiError(
                    409,
                    "RESULT_NOT_READY",
                    f"job is {job.status}",
                    retryable=not JobStatus(job.status).terminal,
                    details={"status": job.status, "error_code": job.error_code},
                )
            rev = s.execute(
                select(RevisionRow).where(
                    RevisionRow.tenant_id == scope.tenant_id,
                    RevisionRow.document_id == job.document_id,
                    RevisionRow.revision == job.result_revision,
                )
            ).scalar_one()
            if projection == "local_ocr":
                authorize(scope, "jobs:create")
                authorize(scope, "trace:read")
                authorize(scope, "evidence:sensitive")
            bundle, warnings = ev_api.scoped_bundle(scope, rev)
            if view == "reviewed":
                authorize(scope, "reviews:read")
                decisions = revision_decisions(s, scope.tenant_id, job.document_id, rev.revision)
                # A correction may repeat a hidden alternative even if the primary is visible.
                counts = {f["name"]: len(f.get("alternatives", [])) for f in rev.ir["fields"]}
                allowed = {
                    f"field:{f['name']}"
                    for f in bundle["fields"]
                    if "REDACTED_BY_ACL" not in f.get("reasons", [])
                    and len(f.get("alternatives", [])) == counts[f["name"]]
                }
                visible = [d for d in decisions if d.target in allowed]
                if visible:
                    bundle = apply_decisions(bundle, visible, session=s)
            if projection == "preview":
                return {
                    "job_id": job.id,
                    "document_id": job.document_id,
                    "revision": rev.revision,
                    **ev_api.preview_fields(bundle["fields"]),
                }
            scan_options = False
            local_ocr = {}
            if job.profile == "cpu" and "split" not in bundle:
                engines = s.scalar(
                    select(WorkItem.payload["options"]["engines"])
                    .where(WorkItem.job_id == job.id, WorkItem.tenant_id == scope.tenant_id)
                    .order_by(WorkItem.created_at)
                    .limit(1)
                )
                scan_options = isinstance(engines, list) and ctx.intake.supports_scan(engines)
                if isinstance(engines, list) and scan_options and scope.has("operator"):
                    largest = max(
                        (
                            (p.get("width_px") or 0) * (p.get("height_px") or 0)
                            for p in bundle["document"]["pages"]
                        ),
                        default=0,
                    )
                    targets = local_ocr_targets(ctx, engines, largest_page=largest)
                    if targets:
                        local_ocr = {
                            "local_ocr": {"configured": ctx.registry.get(engines[0]).name, "targets": targets}
                        }
            if projection == "local_ocr":
                accepted = None
                if recovery_key:
                    # A browser checkpoint cannot establish ownership or the
                    # parent of a previous run. Verify both against stored jobs.
                    prior = s.scalar(
                        Repo(s, scope)
                        .select(Job)
                        .where(
                            Job.idempotency_key == recovery_key,
                            Job.created_by == scope.principal_id,
                            Job.document_id == job.document_id,
                        )
                    )
                    if prior and s.scalar(
                        select(JobEvent.id)
                        .where(
                            JobEvent.tenant_id == scope.tenant_id,
                            JobEvent.job_id == job.id,
                            JobEvent.kind == "job.rerun",
                            JobEvent.payload["code"].as_string() == prior.id,
                        )
                        .limit(1)
                    ):
                        used = s.scalar(
                            select(WorkItem.payload["options"]["engines"])
                            .where(WorkItem.job_id == prior.id, WorkItem.tenant_id == scope.tenant_id)
                            .order_by(WorkItem.created_at)
                            .limit(1)
                        )
                        if isinstance(used, list) and len(used) == 1 and is_local_ocr_id(used[0]):
                            accepted = {"job_id": prior.id, "engine": used[0]}
                return {
                    **({"accepted": accepted} if accepted else {}),
                    "job_id": job.id,
                    "document_id": job.document_id,
                    "revision": rev.revision,
                    "pages": len(bundle["document"]["pages"]),
                    **local_ocr,
                }
            crossings = {
                tid: links
                for page in bundle["document"]["pages"]
                for tid, links in crossing_lines(page).items()
            }
            return {
                "job_id": job.id,
                "status": job.status,
                **({"table_crossings": crossings} if crossings else {}),
                **local_ocr,
                **(
                    {
                        "office_pdf": {
                            k: bundle["office_pdf"][k] for k in ("sha256", "converter", "media_type")
                        }
                    }
                    if "office_pdf" in bundle
                    else {}
                ),
                **({"scan_options": scan_options} if job.profile == "cpu" else {}),
                "partial": job.status == JobStatus.PARTIAL.value,
                "document_id": job.document_id,
                "revision": rev.revision,
                "revision_sha256": rev.ir_sha256,
                **{
                    k: bundle[k]
                    for k in (
                        "document",
                        "fields",
                        "verification",
                        "page_artifacts",
                        "template_route",
                        "body_route",
                        "orientation_summary",
                        "deskew_summary",
                        "page_languages",
                        "split",
                    )
                    if k in bundle
                },
                "warnings": warnings,
            }

    # ---------------------------------------------------------------- documents, artifacts, exports

    @app.get("/api/v1/documents/{document_id}/pages/{page_index}")
    def page(
        scope: Scope, document_id: str, page_index: int, revision: Annotated[int | None, Query(ge=1)] = None
    ) -> dict[str, Any]:
        authorize(scope, "jobs:read")
        with ctx.db.tenant_session(scope) as s:
            rev = ev_api.load_revision(s, scope, document_id, revision)
            bundle, warnings = ev_api.scoped_bundle(scope, rev)
            pages = [p for p in bundle["document"]["pages"] if p["page_index"] == page_index]
            if not pages:
                raise not_found()
            p = pages[0]
            return {
                "document_id": document_id,
                "revision": rev.revision,
                "page": p,
                "warnings": warnings,
                "image": {
                    "artifact_id": p["render_artifact_id"],
                    "width_px": p["width_px"],
                    "height_px": p["height_px"],
                    "coordinate_space": "original_render_px",
                },
            }

    @app.post("/api/v1/documents/{document_id}/projections")
    def projection(
        scope: Scope,
        document_id: str,
        body: ParseProjection,
        revision: Annotated[int | None, Query(ge=1)] = None,
    ) -> dict[str, Any]:
        authorize(scope, "jobs:read")
        with ctx.db.tenant_session(scope) as s:
            rev = ev_api.load_revision(s, scope, document_id, revision)
            n = ev_api.page_count(s, scope, rev)
            return project(rev.ir, body, n, ev_api.hidden_kinds(scope))

    @app.get("/api/v1/documents/{document_id}/fields/{field_name}/evidence")
    def field_evidence(
        scope: Scope,
        document_id: str,
        field_name: Annotated[str, Path_(max_length=200)],
        revision: Annotated[int | None, Query(ge=1)] = None,
    ) -> dict[str, Any]:
        authorize(scope, "jobs:read")
        with ctx.db.tenant_session(scope) as s:
            rev = ev_api.load_revision(s, scope, document_id, revision)
            return ev_api.field_evidence(scope, rev, field_name)

    @app.get("/api/v1/documents/{document_id}/pages/{page_index}/locate")
    def locate(
        scope: Scope,
        document_id: str,
        page_index: Annotated[int, Path_(ge=0)],
        x: Annotated[float, Query(ge=0, le=1e6)],
        y: Annotated[float, Query(ge=0, le=1e6)],
        revision: Annotated[int | None, Query(ge=1)] = None,
    ) -> dict[str, Any]:
        authorize(scope, "jobs:read")
        with ctx.db.tenant_session(scope) as s:
            rev = ev_api.load_revision(s, scope, document_id, revision)
            return ev_api.locate(scope, rev, page_index, x, y)

    @app.get("/api/v1/artifacts/{artifact_id}")
    def artifact(scope: Scope, artifact_id: str) -> Response:
        authorize(scope, "jobs:read")
        with ctx.db.tenant_session(scope) as s:
            repo = Repo(s, scope)
            meta = repo.get(Artifact, artifact_id)
            if meta and meta.visible and meta.tombstoned_at is None:
                ev_api.authorize_artifact(repo, scope, meta)
            art, data = ctx.store.read(repo, artifact_id)
        media = art.media_type if art.media_type in SAFE_MEDIA else "application/octet-stream"
        return Response(
            content=data,
            media_type=media,
            headers={
                "Content-Disposition": f'attachment; filename="{art.id}"',
                "ETag": f'"{art.sha256}"',
                "Content-Security-Policy": "default-src 'none'; sandbox",
            },
        )

    @app.post("/api/v1/documents/{document_id}/exports", status_code=201)
    def create_export(scope: Scope, document_id: str, body: ExportRequest) -> dict[str, Any]:
        row = exports.create(scope, document_id, body.format, body.revision)
        return _export(row)

    @app.post(
        "/api/v1/exports/batch",
        response_class=Response,
        responses={200: {"content": {"application/zip": {"schema": {"type": "string", "format": "binary"}}}}},
    )
    def batch_export(scope: Scope, body: BatchExportRequest) -> Response:
        pdf_gaps: list[int] = []
        archive = exports.batch(
            scope,
            body.job_ids,
            body.format,
            workbook_locale=body.workbook_locale,
            include_table_cells=body.include_table_cells,
            include_ocr_conflicts=body.include_ocr_conflicts,
            require_latest=body.require_latest,
            review_snapshots=body.review_snapshots,
            pdf_gaps=pdf_gaps,
        )
        return Response(
            archive,
            media_type="application/zip",
            headers={
                "Content-Disposition": 'attachment; filename="omniocr-batch.zip"',
                **({"X-OmniOCR-PDF-Gaps": ",".join(map(str, pdf_gaps))} if pdf_gaps else {}),
                "ETag": f'"{hashlib.sha256(archive).hexdigest()}"',
                "Cache-Control": "no-store",
            },
        )

    @app.get("/api/v1/exports/{export_id}")
    def get_export(scope: Scope, export_id: str) -> dict[str, Any]:
        authorize(scope, "jobs:read")
        authorize(scope, "evidence:sensitive")
        with ctx.db.tenant_session(scope) as s:
            row = Repo(s, scope).get(ExportRow, export_id)
            if row is None or not document_live(s, scope.tenant_id, row.document_id):
                raise not_found()
            return _export(row)

    @app.delete("/api/v1/documents/{document_id}", status_code=202)
    def delete_doc(scope: Scope, document_id: str) -> dict[str, Any]:
        try:
            t = delete_document(ctx.db, scope, document_id, ledger=ledger)
        except lifecycle.LifecycleError as exc:
            raise ApiError(exc.status, exc.code, exc.detail) from exc
        except LookupError as exc:
            raise not_found() from exc
        except PermissionError as exc:
            if str(exc) != "LEGAL_HOLD":
                raise
            raise ApiError(409, "LEGAL_HOLD", "document is under legal hold") from exc
        report = lifecycle.deletion_report(ctx.db, ledger, scope, document_id)
        return {
            "document_id": t.document_id,
            "status": "tombstoned",
            "already_deleted": t.already_deleted,
            "purge": "SCHEDULED" if report["purged_at"] is None else "DONE",
            "purge_after": report["purge_after"],
            "report_url": f"/api/v1/documents/{document_id}/deletion-report",
        }

    @app.get("/api/v1/documents/{document_id}/deletion-report")
    def deletion_report(scope: Scope, document_id: str) -> dict[str, Any]:
        try:
            return lifecycle.deletion_report(ctx.db, ledger, scope, document_id)
        except lifecycle.LifecycleError as exc:
            raise ApiError(exc.status, exc.code, exc.detail) from exc

    @app.put("/api/v1/documents/{document_id}/legal-hold")
    def legal_hold(scope: Scope, document_id: str, body: HoldBody) -> dict[str, Any]:
        try:
            return lifecycle.set_legal_hold(ctx.db, scope, document_id, body.hold, body.reason)
        except lifecycle.LifecycleError as exc:
            raise ApiError(exc.status, exc.code, exc.detail) from exc

    @app.post("/api/v1/lifecycle/purge")
    def purge(scope: Scope) -> dict[str, Any]:
        """Purge this tenant's tombstoned documents whose grace period has passed (admin only)."""
        authorize(scope, "lifecycle:admin")
        try:
            done = lifecycle.purge_due(ctx.db, ctx.store, ledger, tenant_id=scope.tenant_id)
        except lifecycle.LifecycleError as exc:
            raise ApiError(exc.status, exc.code, exc.detail) from exc
        return {
            "purged": [r.document_id for r in done if r.outcome == "purged"],
            "outcomes": {
                o: sum(1 for r in done if r.outcome == o) for o in sorted({r.outcome for r in done})
            },
        }

    @app.get("/api/v1/audit")
    def audit(
        scope: Scope,
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
        cursor: Annotated[str | None, Query(max_length=200)] = None,
    ) -> dict[str, Any]:
        """Audit trail of this tenant (separate permission); actions, actors and targets, never content."""
        authorize(scope, "audit:read")
        with ctx.db.tenant_session(scope) as s:
            stmt = (
                select(AuditEvent)
                .where(AuditEvent.tenant_id == scope.tenant_id)
                .order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
                .limit(limit + 1)
            )
            if cursor:
                t, i = ops_api.decode_cursor(cursor)
                stmt = stmt.where(
                    or_(AuditEvent.created_at < t, and_(AuditEvent.created_at == t, AuditEvent.id < i))
                )
            rows = list(s.execute(stmt).scalars())
            more = len(rows) > limit
            rows = rows[:limit]
            return {
                "events": [
                    {
                        "id": e.id,
                        "actor": e.actor,
                        "action": e.action,
                        "target": e.target,
                        "at": e.created_at.isoformat(),
                    }
                    for e in rows
                ],
                "next_cursor": ops_api.encode_cursor(rows[-1].created_at, rows[-1].id) if more else None,
            }

    # ---------------------------------------------------------------- reviews

    @app.post("/api/v1/batches/{batch_id}/reviews/number-index/{document_id}")
    def build_number_index(
        scope: Scope,
        batch_id: Annotated[str, Path_(pattern=r"^batch_[0-9a-f]{32}$")],
        document_id: Annotated[str, Path_(pattern=r"^doc_[a-zA-Z0-9]{1,36}$")],
    ) -> dict[str, Any]:
        with ctx.db.tenant_session(scope) as s:
            return index_document_numbers(Repo(s, scope), batch_id, document_id)

    @app.get("/api/v1/batches/{batch_id}/reviews/files")
    def batch_review_files(
        scope: Scope,
        batch_id: Annotated[str, Path_(pattern=r"^batch_[0-9a-f]{32}$")],
        queue: Queue = "pending",
        limit: Annotated[int, Query(ge=1, le=100)] = 20,
        after_document: Annotated[str | None, Query(min_length=1, max_length=40)] = None,
    ) -> dict[str, Any]:
        """Current review counts per document in this queue, excluding OCR content."""
        authorize(scope, "reviews:read")
        authorize(scope, "jobs:read")
        with ctx.db.tenant_session(scope) as s:
            return batch_queue(
                Repo(s, scope),
                batch_id,
                queue,
                None,
                None,
                limit,
                None,
                by_file=True,
                after_document=after_document,
            )

    @app.get("/api/v1/batches/{batch_id}/reviews")
    def batch_reviews(
        scope: Scope,
        batch_id: Annotated[str, Path_(pattern=r"^batch_[0-9a-f]{32}$")],
        queue: Queue = "pending",
        kind: Kind | None = None,
        focus: Focus | None = None,
        document_id: Annotated[str | None, Query(min_length=1, max_length=40)] = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 30,
        cursor: Annotated[str | None, Query(max_length=200)] = None,
    ) -> dict[str, Any]:
        authorize(scope, "reviews:read")
        authorize(scope, "jobs:read")
        with ctx.db.tenant_session(scope) as s:
            page = batch_queue(
                Repo(s, scope),
                batch_id,
                queue,
                kind,
                document_id,
                limit,
                ops_api.decode_cursor(cursor) if cursor else None,
                focus=focus,
            )
        after = page.pop("after")
        page["next_cursor"] = ops_api.encode_cursor(*after) if after else None
        return page

    @app.get("/api/v1/reviews")
    def reviews(
        scope: Scope,
        source_conflicts_only: bool = False,
        amount_alerts_only: bool = False,
        field_name: Annotated[str | None, Query(min_length=1, max_length=512)] = None,
        status: Annotated[str | None, Query(pattern=r"^[a-z_]+$")] = "open",
        job_id: Annotated[str | None, Query(max_length=40)] = None,
        review_id: Annotated[str | None, Query(min_length=1, max_length=40)] = None,
        source_page: Annotated[int | None, Query(ge=0, le=2147483647)] = None,
        source_anchor: Annotated[str | None, Query(min_length=1, max_length=80)] = None,
        field_path: Annotated[str | None, Query(min_length=1, max_length=234)] = None,
        revision: Annotated[int | None, Query(ge=1, le=2147483647)] = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
        cursor: Annotated[str | None, Query(max_length=200)] = None,
    ) -> dict[str, Any]:
        authorize(scope, "reviews:read")
        if (source_page is not None or source_anchor is not None) and (
            not job_id
            or revision is None
            or source_page is None
            or field_path is not None
            or amount_alerts_only
        ):
            raise ApiError(422, "INVALID_QUERY", "OCR review requires a job, revision and source page")
        if field_path is not None and (not job_id or revision is None):
            raise ApiError(422, "INVALID_QUERY", "Field review requires a job and revision")
        if review_id is not None and not job_id:
            raise ApiError(422, "INVALID_QUERY", "Review link requires a job")
        with ctx.db.tenant_session(scope) as s:
            # Project supersession without mutating the original review history.
            stale = and_(ReviewItem.status.in_(OPEN), ~_current_review())
            stmt = (
                Repo(s, scope)
                .select(ReviewItem)
                .add_columns(stale.label("superseded"))
                .where(ReviewItem.document_id.in_(live_docs))
                .order_by(ReviewItem.created_at, ReviewItem.id)
                .limit(limit + 1)
            )
            if source_conflicts_only or source_page is not None:
                stmt = stmt.where(_source_conflict())
            if source_page is not None:
                stmt = stmt.where(ReviewItem.target == f"page:{source_page}")
            if source_anchor is not None:
                stmt = stmt.where(ReviewItem.atom_id == source_anchor)
            if field_name is not None:
                stmt = stmt.where(ReviewItem.target == f"field:{field_name}")
            if amount_alerts_only:
                stmt = stmt.where(_amount_alert(s.get_bind().dialect.name))
            if status == "pending":
                stmt = stmt.where(_pending_review())
            elif status == "stale":
                stmt = stmt.where(stale)
            elif status in OPEN:
                stmt = stmt.where(ReviewItem.status == status, _current_review())
            elif status and status != "all":
                stmt = stmt.where(ReviewItem.status == status)
            if job_id:
                stmt = stmt.where(ReviewItem.job_id == job_id)
            if review_id is not None:
                stmt = stmt.where(ReviewItem.id == review_id)
            if field_path is not None:
                stmt = stmt.where(ReviewItem.target == f"field:{field_path}")
            if revision is not None:
                stmt = stmt.where(ReviewItem.revision == revision)
            if cursor:
                t, i = ops_api.decode_cursor(cursor)
                stmt = stmt.where(
                    or_(ReviewItem.created_at > t, and_(ReviewItem.created_at == t, ReviewItem.id > i))
                )
            rows = list(s.execute(stmt))
            more = len(rows) > limit
            rows = rows[:limit]
            return {
                "next_cursor": ops_api.encode_cursor(rows[-1][0].created_at, rows[-1][0].id)
                if more
                else None,
                "reviews": [
                    {
                        "id": r.id,
                        "job_id": r.job_id,
                        "document_id": r.document_id,
                        "revision": r.revision,
                        "atom_id": r.atom_id,
                        "target": r.target,
                        "reason_codes": r.reason_codes,
                        "status": "stale" if superseded else r.status,
                    }
                    for r, superseded in rows
                ],
            }

    app.state.ctx = ctx
    app.state.pool = pool
    return app


def _job_summary(job: Job) -> dict[str, Any]:
    return {
        "job_id": job.id,
        "document_id": job.document_id,
        "status": job.status,
        "profile": job.profile,
        "error_code": job.error_code,
        "stop_reason": stop_reason(job.error_code),
        "result_revision": job.result_revision,
        "created_at": job.created_at.isoformat(),
        "updated_at": job.updated_at.isoformat(),
    }


def _export(row: ExportRow) -> dict[str, Any]:
    return {
        "export_id": row.id,
        "document_id": row.document_id,
        "revision": row.revision,
        "format": row.format,
        **({"text_layer": row.manifest["text_layer"]} if "text_layer" in row.manifest else {}),
        "artifact_id": row.artifact_id,
        "sha256": row.manifest.get("sha256"),
        "download_url": f"/api/v1/artifacts/{row.artifact_id}",
    }
