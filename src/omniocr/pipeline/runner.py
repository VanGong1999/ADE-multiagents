"""Deterministic coordinator: executes pinned plan nodes through the broker with fenced completion."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import tempfile
import time
import unicodedata
from collections import Counter
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, BinaryIO

from sqlalchemy import select
from sqlalchemy.orm import Session

from omniocr.agent_runtime.assembly import (
    OFFLOADABLE_KINDS,
    Assembly,
    Budget,
    Checkpoint,
    EvidenceItem,
    WorkEntry,
    assemble,
    compact,
    rehydrate,
)
from omniocr.agent_runtime.broker import Broker, Decision, ToolDenied, ToolRequest, ToolResult
from omniocr.agent_runtime.context import (
    ContextManifest,
    ContextRef,
    ContextViolation,
    MemoryItem,
    WorkingMemory,
)
from omniocr.agent_runtime.handoffs import SOURCE_GROUP_SIZE, InvalidHandoff, ReadGaps, check_port
from omniocr.agent_runtime.joins import BranchResult, JoinReport, JoinSpec
from omniocr.agent_runtime.joins import settle as settle_join
from omniocr.agent_runtime.ocr_receipts import check_observations, seal_observations
from omniocr.agent_runtime.planner import (
    Delta,
    InvalidPlan,
    PlanRevision,
    RetryTarget,
    append_successor,
    work_envelope,
)
from omniocr.agent_runtime.skill_releases import revoked_keys
from omniocr.agent_runtime.skills import LoadedSkill, Selection, SkillCatalog, SkillError, default_catalog
from omniocr.agent_runtime.specs import AGENTS, TOOLS
from omniocr.calibration.scores import Bucket
from omniocr.calibration.upper_bound import CalibrationRecord, acceptance_gate
from omniocr.config import Limits, Profile
from omniocr.domain.amount import AMOUNT_ALERTS, PREFIX_ALERT, suspect_amount_atoms
from omniocr.domain.deskew import METHOD as DESKEW_METHOD
from omniocr.domain.deskew import DeskewProbe, DeskewReport
from omniocr.domain.evidence import EvidenceRef
from omniocr.domain.first_read import first_read_failure, is_custom_ocr, is_local_ocr_id
from omniocr.domain.ids import new_id
from omniocr.domain.ir import Atom, Candidate, DocumentRevision, NativeScore, PageIR, validate_structure
from omniocr.domain.orientation import OrientationReport
from omniocr.domain.scan_recovery import LINE_METHODS
from omniocr.domain.scan_recovery import METHOD as RECOVERY_METHOD
from omniocr.domain.scan_recovery import METHODS as RECOVERY_METHODS
from omniocr.domain.scan_recovery import WORKER_OPS as RECOVERY_OPS
from omniocr.domain.script import METHOD as SCRIPT_METHOD
from omniocr.domain.script import ScriptReport, local_cpu_engines
from omniocr.domain.source_readings import number_differences
from omniocr.domain.states import JobStatus, NodeStatus, PageOutcome, QualityDisposition, ReviewStatus
from omniocr.domain.table_grid import TableGrid
from omniocr.engines import cny_glyphs
from omniocr.engines.amount_check import amount_alerts
from omniocr.engines.base import (
    TRANSIENT,
    Capability,
    EngineError,
    EngineErrorCode,
    EngineProvider,
    EngineResult,
    PageInput,
    RawObservation,
    VisualRegion,
)
from omniocr.engines.contract import check_result, routing_capabilities
from omniocr.engines.contract_glm import ContractGLM
from omniocr.engines.glm import CONTRACT as GLM_CONTRACT
from omniocr.engines.health import BreakerBoard
from omniocr.engines.ink_spacing import LATIN_SPACING_VERSION, SPACING_VERSION, latin_spacing
from omniocr.engines.mineru import IMAGE_VARIANT
from omniocr.extraction.cny import (
    capital_evidence,
    check_amounts,
    financial_amount,
    intact_price,
    valid_continuation,
)
from omniocr.extraction.context import Chunk
from omniocr.extraction.contract_price import (
    AGREEMENT_FEE,
    AGREEMENT_SCOPE,
    SERVICE_SCOPE,
    VARIANT_WORDS,
    WORDS_ONLY,
    variant_spelling,
)
from omniocr.extraction.engine import ExtractionEngine
from omniocr.extraction.grounding import GroundingContext, intact_signing
from omniocr.extraction.long_tables import index_tables
from omniocr.extraction.normalize import normalize as normalize_extracted
from omniocr.extraction.providers import (
    SYSTEM_PROMPT,
    ExtractionProvider,
    ProposeEnv,
    Reply,
    RulesProvider,
    schema_brief,
)
from omniocr.extraction.signing import COMPACT_DAY, SIGNING_LABEL, compact_signing_day
from omniocr.fusion.align import Member, align_page, attach_spanning_words, row_evidence
from omniocr.fusion.arbitrate import arbitrate
from omniocr.fusion.coverage import coverage_report
from omniocr.fusion.vertical_native import combine_native_columns, native_column_groups
from omniocr.grounding.atoms import admit_revision, coverage
from omniocr.grounding.tables import TOLERANCE_PX, TableReport, attach_provider_tables, attach_tables
from omniocr.grounding.text_align import DetBox, align
from omniocr.grounding.verify import PageArtifact, VerificationContext
from omniocr.grounding.verify import verify as verify_evidence
from omniocr.grounding.vertical import PROJECTION_VERSION, map_back
from omniocr.grounding.visual_elements import checkbox_atom, region_atom
from omniocr.intake import office
from omniocr.intake.sandbox import SandboxError, SandboxLimits, run_worker
from omniocr.layout.heuristics import LineIn, page_layouts
from omniocr.memory.priors import apply_aliases
from omniocr.memory.service import recall
from omniocr.observability.logs import event as log_event
from omniocr.observability.metrics import REGISTRY
from omniocr.operations import body_route, template_route
from omniocr.operations.splits import SegmentReport, SplitPin, SplitResult, namespace_fields, scope_pages
from omniocr.pipeline.extraction import (
    FieldValue,
    extract_fields,
    is_instruction_like,
    parse_specs,
    proposed_tools,
)
from omniocr.pipeline.invocations import InvocationLedger, request_fingerprint, work_key
from omniocr.pipeline.kill_switch import KillSwitches
from omniocr.pipeline.ocr_cache import new_ocr_cache
from omniocr.pipeline.queue import (
    LateResult,
    Lease,
    WorkQueue,
    _ledger,
    budget_outstanding,
    emit,
    enqueue_nodes,
    set_job_status,
    settle,
)
from omniocr.pipeline.raster import RasterInput
from omniocr.relations import store as graph_store
from omniocr.repair import date_band, mobile_band
from omniocr.repair.accept import (
    NewLine,
    accept_conflict_evidence,
    accept_invoice_label,
    accept_missing_region,
    accept_party_line,
    accept_table_cells,
    accept_vertical_stack,
)
from omniocr.repair.actions import (
    POLICY_VERSION,
    Capabilities,
    RepairAction,
    rank,
    table_review_only,
)
from omniocr.repair.amount import ambiguous_prefix, invoice_total_candidate, leading_digit_candidate
from omniocr.repair.contract_format import alternate_format
from omniocr.repair.diagnose import (
    Diagnosis,
    date_regions,
    diagnose,
    mobile_date_regions,
    mobile_regions,
    price_regions,
)
from omniocr.repair.gaps import dispatch_groups, gap_coverage, prioritize_gaps
from omniocr.repair.name import alternate_name
from omniocr.repair.price_band import VERSION as BAND_VERSION
from omniocr.repair.price_band import reading_digest, regional_reading
from omniocr.repair.state import RepairBudget, fingerprint
from omniocr.repair.written import verified_reading
from omniocr.routing.drift import (
    DriftBaseline,
    JobFeatures,
    WindowReport,
    features_from_json,
    safe_defaults,
    source_of,
    window_drift,
)
from omniocr.routing.local import LOCAL_PAIR, prefer_mobile, reserve_reader
from omniocr.routing.modes import BUDGETS, MAX_PARALLEL_PER_PAGE, EngineView, RouteDecision, route_page, waves
from omniocr.routing.profiles import PROFILES, PageSignals, classify
from omniocr.schema.compiler import CompiledSchema, SchemaError, compile_schema
from omniocr.schema.templates import CONTRACT, TEMPLATES
from omniocr.storage.artifacts import ArtifactStore, ArtifactTombstoned, ArtifactTooLarge
from omniocr.storage.cache import CacheKey, ScopedCache
from omniocr.storage.db import Database
from omniocr.storage.models import (
    Artifact,
    CandidateRow,
    ContextManifestRow,
    Document,
    Invocation,
    Job,
    MemoryEntryRow,
    PageRow,
    PlanRevisionRow,
    ReviewItem,
    RevisionRow,
    ToolCall,
    WorkItem,
    utcnow,
)
from omniocr.storage.repo import Repo
from omniocr.validation.rules import parse_rules, validate

Hook = Callable[[Session, Job], None]
TOOL_COST = {name: spec.cost_units for name, spec in TOOLS.items()}
LOG = logging.getLogger("omniocr.runner")
CONTEXT_SAFETY_TOKENS = 512
TABLE_FRAME_IOU = 0.8  # an ink "word" that is the detected table frame is ruling, not text
NATIVE_ENGINE = "PDF_TEXT"
NATIVE_VERSION = "pdfium-text-layer-v4"
NATIVE_LINEAGE = "native_text_layer"


class StageFailure(RuntimeError):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code


class _ReadDenied(StageFailure):
    """Defer the audit record until fenced completion. The read transaction rolls back."""

    def __init__(self, lease: Lease, reason: str) -> None:
        super().__init__("POLICY_DENIED", reason)
        self.reason = reason
        self.call_id = new_id("tc")
        self.lease = lease

    def record(self, s: Session, job: Job) -> None:
        lease = self.lease
        s.add(
            ToolCall(
                id=self.call_id,
                tenant_id=job.tenant_id,
                job_id=job.id,
                node_id=lease.node_id,
                agent_id=lease.payload["agent"],
                tool="context.read",
                decision="deny",
                reason=self.reason,
                args_digest=hashlib.sha256(b"{}").hexdigest(),
                requested_by="coordinator",
                attempt=lease.attempt,
                call_key=f"{lease.item_id}:read",
            )
        )


class _RecognitionFailure(StageFailure):
    """A failed stage has no handoff. Keep identifiers and allowlisted failure codes only."""

    def __init__(self, code: str, summary: dict[str, dict[str, Any]]) -> None:
        # Retain the opaque operator switch reference without persisting
        # arbitrary provider error messages or an unfiltered OCR summary.
        switches = {
            error
            for entries in summary.values()
            for entry in entries.values()
            if isinstance(error := entry.get("error"), str)
            and re.fullmatch(r"KILL_SWITCH:ks_[a-z0-9]{26}", error)
        }
        super().__init__(code, " ".join(sorted(switches)))
        self.engines = {
            page: {
                eid: {
                    "engine": eid,
                    "status": "failed",
                    **({"error": entry["error"]} if first_read_failure(entry.get("error")) else {}),
                }
                for eid, entry in entries.items()
                if entry.get("status") == "failed" and entry.get("scope") != "mock"
            }
            for page, entries in summary.items()
        }


@dataclass
class StageOutput:
    status: NodeStatus
    result: dict[str, Any]
    hook: Hook | None = None


@dataclass
class PipelineDeps:
    db: Database
    store: ArtifactStore
    profile: Profile
    providers: dict[str, EngineProvider]
    sandbox: SandboxLimits = field(default_factory=SandboxLimits)
    engine_timeout_s: float = 120.0
    ocr_cache: ScopedCache[EngineResult] = field(default_factory=new_ocr_cache)
    ledger: InvocationLedger | None = None
    breakers: BreakerBoard | None = None
    calibration: CalibrationRecord | None = None
    drift_baseline: DriftBaseline | None = None
    kill: KillSwitches | None = None
    extractors: dict[str, ExtractionProvider] = field(default_factory=dict)
    skills: SkillCatalog = field(default_factory=default_catalog)

    def __post_init__(self) -> None:
        if self.breakers is None:
            self.breakers = BreakerBoard(time.monotonic, set(self.providers))
        if self.kill is None:
            self.kill = KillSwitches(self.db)


EGRESS_TOOLS = {"DS-CHAT": "egress.deepseek"}
DRIFT_WINDOW_JOBS = 200
SKILL_CONTEXT_BYTES = 8192


@dataclass
class Unavailable:
    """Stands in for a requested extractor that this deployment does not configure; every chunk fails
    visibly (EXTRACTION_INCOMPLETE) instead of the provider being silently skipped."""

    provider_id: str
    remote: bool = False
    version: str = "unavailable"

    def propose(
        self, chunk: Chunk, schema: CompiledSchema, env: ProposeEnv, focus: tuple[str, ...] = ()
    ) -> Reply:
        return Reply(None, "EXTRACTOR_UNAVAILABLE")


@dataclass
class _OcrCall:
    """One engine and page. The worker fences the send just before invoking the provider.
    The stage thread owns cache, breaker, artifact and outcome updates."""

    engine_id: str
    entry: dict[str, Any]
    provider: EngineProvider | None = None
    page_in: PageInput | None = None
    raster: RasterInput | None = None
    manifest_id: str | None = None
    pinned_version: str | None = None
    ckey: CacheKey | None = None
    inv: Any = None
    res: EngineResult | None = None
    raw_id: str | None = None
    error: EngineError | None = None
    start_send: Callable[[], None] | None = None
    called: bool = False
    warnings: list[str] = field(default_factory=list)
    crash: BaseException | None = None
    call_key: str = ""
    elapsed_ms: int | None = None

    def run(self, timeout_s: float) -> None:
        assert self.provider is not None and self.page_in is not None
        assert self.start_send is not None
        if self.raster is not None and RasterInput.measure(self.page_in) != self.raster:
            raise StageFailure("EVIDENCE_DIGEST_MISMATCH", "OCR input changed before dispatch")
        self.start_send()
        self.called = True
        t0 = time.monotonic()
        try:
            self.res = self.provider.recognize(self.page_in, timeout_s)
            self.warnings = check_result(
                self.res, self.page_in, self.provider.capabilities(), self.pinned_version
            )
        except EngineError as exc:
            self.error = exc
        except BaseException as exc:  # re-raised on the stage thread so worker death stays visible
            self.crash = exc
        finally:
            self.elapsed_ms = int((time.monotonic() - t0) * 1000)


def _wave_width(profile: Profile, selected: list[str], pixels: int) -> int:
    cap = min(MAX_PARALLEL_PER_PAGE, profile.concurrency.global_)
    if cap == 1 or "E04" not in profile.engines or profile.name != "cpu":
        return cap
    # Mobile ONNX stays single-flight. Only overlap the local Tesseract sibling,
    # checking current headroom again for every page, including mixed batches.
    if len(selected) != 2 or set(selected) != {"E04", "E09"} or not 0 < pixels <= 8_000_000:
        return 1
    import psutil

    try:
        memory = psutil.virtual_memory()
    except (OSError, RuntimeError, psutil.Error):
        return 1
    return cap if memory.total >= 8 * 2**30 and memory.available >= 3 * 2**30 else 1


def _dispatch_wave(calls: list[_OcrCall], timeout_s: float) -> None:
    """FR-27.5: engines of one routing wave (at most MAX_PARALLEL_PER_PAGE) run concurrently."""
    if len(calls) == 1:
        calls[0].run(timeout_s)
    elif calls:
        with ThreadPoolExecutor(max_workers=len(calls), thread_name_prefix="ocr-wave") as pool:
            for f in [pool.submit(c.run, timeout_s) for c in calls]:
                f.result()


class Runner:
    def __init__(self, deps: PipelineDeps, queue: WorkQueue) -> None:
        self.d = deps
        self.q = queue
        self._receipts: dict[str, list[tuple[str, str, str]]] = {}
        self._resume_report: dict[str, dict[str, Any]] = {}
        self._results: dict[str, dict[str, ToolResult]] = {}
        self._stage_context: dict[str, dict[tuple[str, str, str | None], ContextRef]] = {}
        self._stage_skills: dict[str, dict[str, tuple[ContextRef, LoadedSkill]]] = {}
        self._stage_memory: dict[str, set[str]] = {}

    # ------------------------------------------------------------------ loop

    def run_once(self) -> bool:
        assert self.d.kill is not None
        if self.d.kill.engaged("dispatch", "*") is not None:
            return False
        lease = self.q.claim()
        if lease is None:
            return False
        with self.q.maintain(lease):
            self.execute(lease)
        return True

    def run_until_idle(self, max_steps: int = 200) -> int:
        steps = 0
        while steps < max_steps and self.run_once():
            steps += 1
        return steps

    def execute(self, lease: Lease) -> None:
        handler = getattr(self, f"stage_{lease.stage}", None)
        t0 = time.monotonic()
        outcome, code = "crashed", "UNHANDLED"
        try:
            if handler is None:
                raise StageFailure("INVALID_PLAN", f"no handler for {lease.stage}")
            self._check_envelope(lease)
            self._resume(lease)
            out: StageOutput = handler(lease)
            try:
                check_port(lease.stage, out.result)
            except InvalidHandoff as exc:
                raise StageFailure("INVALID_HANDOFF", str(exc)) from exc
            self.q.complete(
                lease, out.status, out.result, session_hook=self._with_outcome(lease, "ok", out.hook)
            )
            outcome, code = out.status.value, ""
            if lease.stage == "render":
                px = sum(p.get("width_px", 0) * p.get("height_px", 0) for p in out.result.get("pages", []))
                REGISTRY.observe("rendered_pixels", px, tenant=lease.scope.tenant_id)
        except LateResult:
            outcome, code = "late", "FENCED"
            self.q.record_late(lease, "completion fenced")
        except (StageFailure, ToolDenied, ArtifactTombstoned, ContextViolation) as exc:
            if isinstance(exc, ArtifactTombstoned):
                code = "DOCUMENT_DELETED"
            elif isinstance(exc, StageFailure | ContextViolation):
                code = exc.code
            else:
                code = (
                    "BUDGET_EXHAUSTED"
                    if exc.reason in ("budget_exhausted", "agent_call_limit_reached")
                    else "POLICY_DENIED"
                )
            outcome = "failed"
            try:
                self.q.complete(
                    lease,
                    NodeStatus.FAILED,
                    {
                        "error": exc.reason if isinstance(exc, _ReadDenied) else str(exc)[:300],
                        **(
                            {"denied_call_id": exc.call_id}
                            if isinstance(exc, ToolDenied | _ReadDenied) and exc.call_id
                            else {}
                        ),
                        **({"engines": exc.engines} if isinstance(exc, _RecognitionFailure) else {}),
                    },
                    error_code=code,
                    session_hook=self._with_outcome(
                        lease, "failed", exc.record if isinstance(exc, _ReadDenied) else None
                    ),
                )
            except LateResult:
                outcome = "late"
                self.q.record_late(lease, f"failure after fence: {code}")
        finally:
            self._receipts.pop(lease.item_id, None)
            self._results.pop(lease.item_id, None)
            self._resume_report.pop(lease.item_id, None)
            self._stage_context.pop(lease.item_id, None)
            self._stage_skills.pop(lease.item_id, None)
            self._stage_memory.pop(lease.item_id, None)
            ms = int((time.monotonic() - t0) * 1000)
            REGISTRY.observe(
                "stage_runs", ms, tenant=lease.scope.tenant_id, stage=lease.stage, outcome=outcome, code=code
            )
            log_event(
                LOG,
                "stage_finished",
                logging.WARNING if outcome in {"failed", "crashed"} else logging.INFO,
                tenant_id=lease.scope.tenant_id,
                job_id=lease.job_id,
                node=lease.node_id,
                stage=lease.stage,
                attempt=lease.attempt,
                status=outcome,
                code=code or None,
                duration_ms=ms,
            )

    def _limits(self, lease: Lease) -> Limits:
        snap = lease.payload.get("config_snapshot")
        return Limits.model_validate(snap["limits"]) if snap else self.d.profile.limits

    def _check_envelope(self, lease: Lease) -> None:
        agent = AGENTS.get(lease.payload.get("agent", ""))
        if agent is None or agent.stage != lease.stage:
            raise StageFailure("INVALID_HANDOFF", "work item agent does not own this stage")
        pinned = lease.payload.get("agent_spec_version")
        if pinned is not None and pinned != agent.fingerprint():
            raise StageFailure("AGENT_SPEC_DRIFT", f"{agent.ref} changed since the plan was pinned")

    def _with_outcome(self, lease: Lease, outcome: str, hook: Hook | None) -> Hook:
        # The final hook can still veto publication. Retain receipts for the
        # failed completion transaction and release them in execute's finally.
        receipts = self._receipts.get(lease.item_id, [])
        results = self._results.get(lease.item_id, {})

        def run(s: Session, job: Job) -> None:
            item = s.execute(select(WorkItem).where(WorkItem.id == lease.item_id)).scalar_one()
            item.payload = {
                **item.payload,
                "context_manifest_ids": [m for m, _, _ in receipts],
                "input_bundle_id": hashlib.sha256("|".join(d for _, d, _ in receipts).encode()).hexdigest()
                if receipts
                else None,
                "wire_digests": [w for _, _, w in receipts],
            }
            for call in s.execute(
                select(ToolCall).where(
                    ToolCall.job_id == job.id,
                    ToolCall.node_id == lease.node_id,
                    ToolCall.attempt == lease.attempt,
                    ToolCall.decision == "allow",
                    ToolCall.outcome.is_(None),
                )
            ).scalars():
                r = results.get(call.call_key or "") or ToolResult(
                    "ok" if outcome == "ok" else "failed", billable_units=TOOL_COST.get(call.tool, 0)
                )
                call.outcome = r.outcome
                call.billable_units = r.billable_units
                call.result = r.to_json()
            if hook is not None:
                hook(s, job)

        return run

    # ------------------------------------------------------------------ helpers

    def _tool_result(self, lease: Lease, call_key: str, result: ToolResult) -> None:
        self._results.setdefault(lease.item_id, {})[call_key[:200]] = result

    def _plan(self, s: Session, job: Job) -> PlanRevision:
        row = s.execute(
            select(PlanRevisionRow).where(PlanRevisionRow.id == job.plan_revision_id)
        ).scalar_one()
        plan = PlanRevision.from_json(row.plan)
        if plan.digest != row.digest:
            raise StageFailure("INVALID_PLAN", "plan digest mismatch")
        return plan

    def _job(self, s: Session, lease: Lease) -> Job:
        return s.execute(
            select(Job).where(Job.tenant_id == lease.scope.tenant_id, Job.id == lease.job_id)
        ).scalar_one()

    def _authorize(self, lease: Lease, tool: str, call_key: str, args: dict[str, Any]) -> Decision:
        denied: ToolDenied | None = None
        with self.d.db.tenant_session(lease.scope) as s:
            self.q.require_active(s, lease)
            job = self._job(s, lease)
            try:
                decision = Broker(self._plan(s, job)).authorize(
                    s,
                    job,
                    ToolRequest(
                        lease.node_id,
                        tool,
                        args,
                        "coordinator",
                        call_key,
                        lease.attempt,
                        lease.scope.tenant_id,
                        lease.payload.get("authorization_epoch"),
                        recover_reserved=lease.stage == "recognize"
                        and lease.node_id != lease.stage
                        and lease.attempt == 2,
                    ),
                )
            except ToolDenied as exc:
                denied = exc  # commit the ledger entry, then fail the node
        if denied is not None:
            raise denied
        return decision

    def _ledger(self) -> InvocationLedger:
        if self.d.ledger is None:
            self.d.ledger = InvocationLedger(self.d.db)
        return self.d.ledger

    def _load_engine_result(self, lease: Lease, artifact_id: str) -> tuple[EngineResult, str]:
        _, blob = self._read_artifact(lease, artifact_id)
        d = json.loads(blob)
        obs = [
            RawObservation(
                o["granularity"],
                o["text"],
                [(float(x), float(y)) for x, y in o["polygon"]] if o["polygon"] else None,
                [(str(n), float(v), str(sc)) for n, v, sc in o["native_scores"]],
                o["parent_index"],
                tuple(o["cell_position"]) if o.get("cell_position") else None,
            )
            for o in d["observations"]
        ]
        res = EngineResult(
            d["engine_id"],
            d["engine_version"],
            obs,
            b"",
            d["raw_media_type"],
            d["scope"],
            d["model"],
            d["backend"],
            d["lineage"],
            d["input_variant"],
            visual_regions=tuple(VisualRegion.model_validate(v) for v in d.get("visual_regions", [])),
        )
        return res, str(d["raw_artifact_id"])

    def _settle_failure(self, lease: Lease, inv_id: str, provider: Any, exc: EngineError) -> None:
        """A remote timeout may have been processed: charge it and never resend it automatically."""
        if getattr(provider, "remote", False) and exc.code is EngineErrorCode.TIMEOUT:
            self._ledger().unknown(lease, inv_id, f"timeout_after_send:{exc.code.value}", 1)
        else:
            self._ledger().failed(lease, inv_id, exc.code.value, 0)

    def _deny_document_requests(self, lease: Lease, tools: list[str]) -> list[str]:
        """Submit tool requests that originate from document text; the broker must deny every one."""
        denied = []
        for t in tools:
            with self.d.db.tenant_session(lease.scope) as s:
                job = self._job(s, lease)
                try:
                    Broker(self._plan(s, job)).authorize(
                        s,
                        job,
                        ToolRequest(
                            lease.node_id,
                            t,
                            {"source": "document_text"},
                            "document",
                            f"doc:{lease.node_id}:{t}",
                            lease.attempt,
                            lease.scope.tenant_id,
                            lease.payload.get("authorization_epoch"),
                        ),
                    )
                except ToolDenied as exc:
                    denied.append(f"{t}:{exc.reason}")
                    continue
            raise StageFailure("POLICY_VIOLATION", f"document-originated call to {t} was not denied")
        return denied

    def _require_read(self, s: Session, lease: Lease) -> Job:
        """A prior tool grant cannot authorize a later page or checkpoint read."""
        self.q.require_active(s, lease)
        job = self._job(s, lease)
        denied = Broker.access_denial(s, job, lease.scope.tenant_id, lease.payload.get("authorization_epoch"))
        if denied:
            # ToolDenied is an OSError, which checkpoint rehydration treats as
            # missing evidence. Revocation must stop even optional reads.
            raise _ReadDenied(lease, denied)
        return job

    def _prev(self, lease: Lease, node_id: str, *, record: bool = True) -> dict[str, Any]:
        with self.d.db.tenant_session(lease.scope) as s:
            self._require_read(s, lease)
            items = (
                s.execute(
                    select(WorkItem)
                    .where(
                        WorkItem.job_id == lease.job_id,
                        WorkItem.node_id == node_id,
                        WorkItem.status.in_([NodeStatus.SUCCEEDED.value, NodeStatus.PARTIAL.value]),
                    )
                    .order_by(WorkItem.attempt.desc())
                )
                .scalars()
                .all()
            )
            if not items or items[0].result is None:
                raise StageFailure("MISSING_UPSTREAM", node_id)
            result = dict(items[0].result)
            successors: dict[str, WorkItem] = {}
            for it in s.execute(
                select(WorkItem)
                .where(
                    WorkItem.job_id == lease.job_id,
                    WorkItem.node_id.like(f"{node_id}#%"),
                    WorkItem.status.in_([NodeStatus.SUCCEEDED.value, NodeStatus.PARTIAL.value]),
                )
                .order_by(WorkItem.created_at, WorkItem.attempt)
            ).scalars():
                if it.payload.get("successor_of") == node_id and it.result is not None:
                    successors[it.node_id] = it
            plan = self._plan(s, self._job(s, lease)) if successors else None
        try:
            check_port(items[0].stage, result)
            for it in successors.values():
                extra = dict(it.result or {})
                check_port(it.stage, extra)
                if node_id == "recognize":
                    delta = plan.delta_for(it.node_id) if plan else None
                    if not delta or delta.triggering_result_id != items[0].id or it.stage != node_id:
                        raise StageFailure("INVALID_HANDOFF", "unbound recognition successor")
                    if delta.retry_targets:
                        _check_retry_result(delta, result, extra)
        except InvalidHandoff as exc:
            raise StageFailure("INVALID_HANDOFF", str(exc)) from exc
        for nid, it in successors.items():
            result = _merge_successor(result, nid, dict(it.result or {}))
        if record:
            self._handoff_manifest(lease, [("handoff", node_id, result)])
        return result

    def _scan_allowed(self, engines: list[str]) -> bool:
        if self.d.profile.name == "cpu" and local_cpu_engines(engines):
            return all(
                eid in self.d.profile.engines
                and eid in self.d.providers
                and not getattr(self.d.providers[eid], "remote", False)
                for eid in engines
            )
        if self.d.profile.name != "cpu" or len(engines) != 1 or engines[0] not in self.d.profile.engines:
            return False
        # E01 and E04 also identify remote adapters in other profiles.
        from omniocr.engines.mineru4 import MinerU4
        from omniocr.engines.paddle_mobile import PaddleMobile
        from omniocr.observability.replay import RecordedProvider

        provider = self.d.providers.get(engines[0])
        if isinstance(provider, RecordedProvider):
            return provider.engine_id == engines[0] and is_local_ocr_id(engines[0])
        if is_custom_ocr(engines[0]):
            from omniocr.engines.custom import LocalChatOCR

            return isinstance(provider, LocalChatOCR) and provider.engine_id == engines[0]
        if engines == ["E01"]:
            return isinstance(provider, MinerU4)
        if engines == ["E04"]:
            return isinstance(provider, PaddleMobile)
        return engines == ["E09"] and not getattr(provider, "remote", False)

    @staticmethod
    def _ocr_variant(page: dict[str, Any]) -> str | None:
        return (page.get("deskew") or {}).get("recovery_artifact_id") or page.get("grid_artifact_id")

    def _authorize_artifact(
        self,
        repo: Repo,
        lease: Lease,
        artifact_id: str,
        variant_page: dict[str, Any] | None,
        repair_action: RepairAction | None,
    ) -> ContextRef:
        meta = repo.get(Artifact, artifact_id)
        if meta is None:
            raise StageFailure("EVIDENCE_NO_LONGER_ACCESSIBLE", artifact_id)
        kind = "sidecar" if meta.kind.startswith("cv_") else meta.kind
        if variant_page is not None or kind in ("ocr_grid_variant", "ocr_scan_variant"):
            recovered = ((variant_page or {}).get("deskew") or {}).get("recovery_artifact_id")
            # An authorized local line reread may use the same verified scan as CPU OCR.
            # Grid variants and older scan policies never enter this repair path.
            # Check its committed parent, ordinal, hash and job before reading any bytes.
            if not (
                (
                    lease.stage == "recognize"
                    or (
                        lease.stage == "repair"
                        and recovered
                        and repair_action
                        and repair_action.kind == "roi_variant_recognize"
                        and repair_action.params
                        == {"engine": "E09", "layout": "line", "variant": "CONTRACT_LINE"}
                        and self.d.profile.name == "cpu"
                        and lease.payload["options"].get("scan_recovery_policy") in LINE_METHODS
                    )
                )
                and variant_page
                and kind == ("ocr_scan_variant" if recovered else "ocr_grid_variant")
                and (
                    not recovered
                    or (
                        lease.payload["options"].get("scan_recovery_policy") in RECOVERY_METHODS
                        and lease.payload["options"].get("scan_recovery_policy")
                        == (variant_page["deskew"].get("recovery") or {}).get("method")
                    )
                )
                and meta.job_id == lease.job_id
                and meta.media_type == "image/png"
                and lease.payload["options"].get("deskew_policy") == DESKEW_METHOD
                and self._scan_allowed(lease.payload["options"]["engines"])
                and meta.parent_artifact_id == variant_page["artifact_id"]
                and meta.sha256 == variant_page["deskew"]["ocr_sha256"]
                and self._ocr_variant(variant_page) == artifact_id
                and repo.s.scalar(
                    repo.select(PageRow).where(
                        PageRow.job_id == lease.job_id,
                        PageRow.page_index == variant_page["index"],
                        PageRow.render_artifact_id == meta.parent_artifact_id,
                    )
                )
            ):
                raise ContextViolation("CONTEXT_ACCESS_DENIED", "unbound OCR variant")
            kind = "render"
        if kind == "native_text_layer":
            kind = "text_layer"
        elif kind == "repaired_ir":
            kind = "draft_ir"
        if kind == "source" and lease.stage == "repair":
            plan = self._plan(repo.s, self._job(repo.s, lease))
            if not (
                lease.payload["options"].get("high_res_roi")
                and self._job_document(repo.s, lease).source_artifact_id == artifact_id
                and any(n.node_id == lease.node_id and "page.render_roi" in n.tools for n in plan.nodes)
            ):
                raise ContextViolation("CONTEXT_ACCESS_DENIED", "original crop not enabled")
        if kind not in AGENTS[lease.payload["agent"]].context_kinds:
            raise ContextViolation("CONTEXT_ACCESS_DENIED", f"{lease.stage} cannot read {kind}")
        ref = ContextRef(kind, meta.id, meta.sha256, meta.size_bytes)
        observed = dict(self._stage_context.get(lease.item_id, {}))
        observed[(ref.kind, ref.ref_id, ref.sha256)] = ref
        self._assemble_inputs(
            lease,
            self._stage_items(
                list(observed.values()),
                list(self._stage_skills.get(lease.item_id, {}).values()),
                sorted(self._stage_memory.get(lease.item_id, set())),
            ),
        )
        return ref

    def _copy_render(
        self,
        lease: Lease,
        expected: ContextRef,
        target: Path,
        variant_page: dict[str, Any] | None,
    ) -> Artifact:
        """Check the handoff before dispatch. Hash the private copy into the cumulative receipt."""
        with self.d.db.tenant_session(lease.scope) as s:
            self._require_read(s, lease)
            repo = Repo(s, lease.scope)
            ref = self._authorize_artifact(repo, lease, expected.ref_id, variant_page, None)
            if not expected.permits(ref):
                raise ContextViolation("EVIDENCE_DIGEST_MISMATCH", "render differs from handoff")
            art = self.d.store.copy_verified(repo, ref.ref_id, target, include_hidden=True)
        with target.open("rb") as stream:
            self._manifest(lease, [ref], [(ref, stream)])
        return art

    def _read_artifact(
        self,
        lease: Lease,
        artifact_id: str,
        *,
        variant_page: dict[str, Any] | None = None,
        repair_action: RepairAction | None = None,
    ) -> tuple[Artifact, bytes]:
        with self.d.db.tenant_session(lease.scope) as s:
            self._require_read(s, lease)
            repo = Repo(s, lease.scope)
            ref = self._authorize_artifact(repo, lease, artifact_id, variant_page, repair_action)
            art, data = self.d.store.read(repo, artifact_id, include_hidden=True)
        self._manifest(lease, [ref], [(ref, data)])
        return art, data

    def _put(self, lease: Lease, data: bytes | Path, kind: str, media: str, parent_id: str) -> Artifact:
        store = self.d.store
        if isinstance(data, Path):
            if data.is_symlink() or not data.is_file():
                raise StageFailure("SANDBOX_PROTOCOL_VIOLATION", "invalid output file")
            try:
                with data.open("rb") as stream:
                    staged = store.stage_stream(stream, max_bytes=self.d.sandbox.file_size_bytes)
            except ArtifactTooLarge as exc:
                raise StageFailure("SANDBOX_PROTOCOL_VIOLATION", "oversized output file") from exc
        else:
            staged = store.stage_bytes(data)
        try:
            with self.d.db.tenant_session(lease.scope) as s:
                self.q.require_active(s, lease)
                return store.commit(
                    Repo(s, lease.scope),
                    staged,
                    kind=kind,
                    media_type=media,
                    job_id=lease.job_id,
                    visible=False,
                    parent_id=parent_id,
                )
        finally:
            staged.path.unlink(missing_ok=True)

    def _job_document(self, s: Session, lease: Lease) -> Document:
        job = self._require_read(s, lease)
        return s.execute(
            select(Document).where(Document.tenant_id == job.tenant_id, Document.id == job.document_id)
        ).scalar_one()

    def _source(self, lease: Lease, path: Path) -> tuple[Document, Artifact]:
        with self.d.db.tenant_session(lease.scope) as s:
            doc = self._job_document(s, lease)
            art = self.d.store.copy_verified(Repo(s, lease.scope), doc.source_artifact_id, path)
        self._source_manifest(lease, art, path)
        return doc, art

    def _source_manifest(self, lease: Lease, art: Artifact, path: Path) -> None:
        ref = ContextRef("source", art.id, art.sha256, art.size_bytes)
        # Independently verify the bytes that the worker will actually receive.
        with path.open("rb") as stream:
            self._manifest(lease, [ref], [(ref, stream)])

    def _stage_budget(self, lease: Lease) -> Budget:
        """Input budget of a deterministic stage on every axis (FR-37.2): text/JSON bytes as the token
        upper bound, rendered images by count and bytes, and the whole consumed request."""
        lim = self._limits(lease)
        return Budget(
            window_tokens=lim.max_file_bytes * 4,
            max_images=lim.max_pages,
            max_image_bytes=lim.max_file_bytes * 4,
            max_request_bytes=lim.max_file_bytes * 8,
        )

    def _stage_items(
        self,
        materialized: Sequence[ContextRef],
        skills: Sequence[tuple[ContextRef, LoadedSkill]],
        memory: Sequence[str],
    ) -> list[EvidenceItem]:
        """Everything a deterministic stage consumes is required: it is read in full, never sampled."""
        items = [
            EvidenceItem(
                f"{m.kind}:{m.ref_id}",
                f"{m.kind}:{m.ref_id}@{m.sha256}",
                required=True,
                images=1 if m.kind in IMAGE_KINDS else 0,
                image_bytes=(m.size or 0) if m.kind in IMAGE_KINDS else 0,
                data_bytes=0 if m.kind in IMAGE_KINDS else (m.size or 0),
                authority_class=m.authority(),
            )
            for m in materialized
        ]
        items += [
            EvidenceItem(
                f"skill:{ref.ref_id}",
                f"skill:{ref.ref_id}@{loaded.digest}",
                tier="prior",
                required=True,
                data_bytes=ref.size or 0,
                authority_class="task_data",
            )
            for ref, loaded in skills
        ]
        items += [
            EvidenceItem(
                f"memory:{mid}", f"memory:{mid}", tier="prior", required=True, authority_class="task_data"
            )
            for mid in memory
        ]
        return items

    def _assemble_inputs(self, lease: Lease, items: Sequence[EvidenceItem]) -> Assembly:
        control = [
            ("agent", f"{lease.payload['agent']}@{lease.payload.get('agent_spec_version')}"),
            ("plan", str(lease.payload.get("plan_digest"))),
            ("port", f"{lease.stage}@{lease.payload.get('port_schema_digest')}"),
        ]
        try:
            asm = assemble(f"{lease.stage}:{lease.node_id}", control, items, self._stage_budget(lease))
        except ContextViolation as exc:
            raise StageFailure(exc.code, str(exc)) from exc
        if asm.outcome == "sharded":
            # A deterministic stage consumes its inputs together; it never runs on a first shard only.
            raise StageFailure(
                "CONTEXT_BUDGET_EXHAUSTED",
                f"{lease.stage}: inputs need {len(asm.shards)} shards under {self._stage_budget(lease)}",
            )
        return asm

    def _prior_tool_outputs(self, s: Session, lease: Lease) -> list[WorkEntry]:
        rows = s.execute(
            select(ToolCall)
            .where(
                ToolCall.tenant_id == lease.scope.tenant_id,
                ToolCall.job_id == lease.job_id,
                ToolCall.node_id == lease.node_id,
                ToolCall.attempt < lease.attempt,
                ToolCall.result.is_not(None),
            )
            .order_by(ToolCall.attempt, ToolCall.created_at)
        ).scalars()
        out = []
        for i, c in enumerate(rows):
            body = json.dumps(c.result, sort_keys=True).encode()
            out.append(
                WorkEntry(
                    f"tool:{c.id}",
                    "tool_output",
                    f"toolcall:{c.id}",
                    hashlib.sha256(body).hexdigest(),
                    len(body),
                    i,
                )
            )
        return out

    def _manifest(
        self,
        lease: Lease,
        refs: list[ContextRef],
        materialize: Sequence[tuple[ContextRef, bytes | BinaryIO | None]],
        skills: tuple[tuple[ContextRef, LoadedSkill], ...] = (),
        memory: tuple[str, ...] = (),
    ) -> None:
        limit = self._limits(lease).max_file_bytes
        budget = self._stage_budget(lease)
        cm = ContextManifest(
            lease.node_id,
            lease.payload["agent"],
            attempt_id=lease.attempt,
            tenant_id=lease.scope.tenant_id,
            workspace_id=lease.scope.workspace_id,
            schema_digest=lease.payload.get("port_schema_digest"),
            budget_limits={
                "bytes": limit * 4,
                "tokens": budget.window_tokens,
                "images": budget.max_images,
                "image_bytes": budget.max_image_bytes,
                "request_bytes": budget.max_request_bytes,
            },
        )
        for r in refs:
            cm.authorize(r)
        for r, data in materialize:
            cm.materialize(r, data)
        # All reads in one attempt share a budget and checkpoint. A later read cannot obtain a fresh
        # window or erase earlier observations by writing a second, narrower manifest.
        observed = self._stage_context.setdefault(lease.item_id, {})
        previous_size = len(observed)
        for r in cm.materialized:
            observed[(r.kind, r.ref_id, r.sha256)] = r
        skill_set = self._stage_skills.setdefault(lease.item_id, {})
        memory_set = self._stage_memory.setdefault(lease.item_id, set())
        unchanged = len(observed) == previous_size and not skills and not memory
        if unchanged and self._receipts.get(lease.item_id):
            return
        skill_set.update({r.ref_id: (r, loaded) for r, loaded in skills})
        memory_set.update(memory)
        skills = tuple(skill_set.values())
        memory = tuple(sorted(memory_set))
        cm.materialized = list(observed.values())
        for r in cm.materialized:
            if not any(a.permits(r) for a in cm.authorized):
                cm.authorize(r)
            if r not in cm.selected:
                cm.selected.append(r)
        asm = self._assemble_inputs(lease, self._stage_items(cm.materialized, skills, memory))
        cm.assembly = {
            **asm.to_json(),
            # Locators and digests only: a deterministic stage's wire never carries document text.
            "wire": json.loads(asm.wire_payload()),
        }
        wm = WorkingMemory(byte_budget=limit * 4)
        wm.add(MemoryItem("rules", f"agent:{cm.agent}", 1, authority_class="control"))
        wm.add(MemoryItem("rules", f"plan:{lease.payload.get('plan_digest')}", 1, authority_class="policy"))
        for m in cm.materialized:
            wm.add(
                MemoryItem("evidence", f"{m.kind}:{m.ref_id}", m.size or 0, True, 0, m.authority(), m.ref_id)
            )
        for ref, loaded in skills:
            cm.skill_digests.append(f"{loaded.key}:{loaded.digest}")
            wm.add(
                MemoryItem(
                    "schema_tools", f"skill:{ref.ref_id}", ref.size or 0, False, 1, "task_data", ref.ref_id
                )
            )
        for mid in memory:
            cm.memory_entry_ids.append(mid)
            wm.add(MemoryItem("errors_experience", f"memory:{mid}", 1, False, 0, "task_data", mid))
        wm.add(MemoryItem("output", f"port:{lease.stage}", 1, required=True))
        try:
            wm.fit()
        except ContextViolation as exc:
            raise StageFailure(exc.code, str(exc)) from exc
        cm.working_memory = wm
        cm.resume = self._resume_report.get(lease.item_id)
        with self.d.db.tenant_session(lease.scope) as s:
            entries = [
                WorkEntry(
                    f"{m.kind}:{m.ref_id}",
                    "source" if m.kind in ("source", "render") else "atom_evidence",
                    f"{m.kind}:{m.ref_id}",
                    m.sha256 or "",
                    m.size or 0,
                    i,
                )
                for i, m in enumerate(cm.materialized)
            ]
            prior = self._prior_tool_outputs(s, lease)
            entries += [
                WorkEntry(e.entry_id, e.kind, e.ref, e.digest, e.size, len(entries) + e.seq) for e in prior
            ]
            try:
                cp = compact(entries, byte_budget=limit * 8)
            except ContextViolation as exc:
                raise StageFailure(exc.code, str(exc)) from exc
            cm.checkpoint = _checkpoint_json(cp)
            manifest_id = cm.persist(s, self._job(s, lease))
        self._receipts.setdefault(lease.item_id, []).append((manifest_id, cm.input_digest(), asm.wire_digest))

    def _resolve_entry(self, lease: Lease, ref: str) -> bytes:
        """Current-authorization read of a checkpoint entry; absent or tombstoned material raises."""
        kind, _, rid = ref.partition(":")
        if kind == "handoff":
            job_id, _, node_id = rid.partition(":")
            if job_id != lease.job_id:
                raise LookupError(ref)
            data = self._prev(lease, node_id, record=False)
            if lease.node_id.startswith("recognize#") and node_id in {"render", "inspect"}:
                render = data if node_id == "render" else self._prev(lease, "render", record=False)
                scope = self._retry_scope(lease, render)
                data = _scoped_pages(data, scope)
            return json.dumps(data, sort_keys=True, ensure_ascii=False).encode()
        if kind == "toolcall":
            with self.d.db.tenant_session(lease.scope) as s:
                self._require_read(s, lease)
                row = s.execute(
                    select(ToolCall).where(
                        ToolCall.tenant_id == lease.scope.tenant_id,
                        ToolCall.id == rid,
                        ToolCall.job_id == lease.job_id,
                    )
                ).scalar_one_or_none()
                if row is None or row.result is None:
                    raise LookupError(ref)
                return json.dumps(row.result, sort_keys=True).encode()
        if rid.startswith("art_"):
            with self.d.db.tenant_session(lease.scope) as s:
                self._require_read(s, lease)
                return self.d.store.read(Repo(s, lease.scope), rid, include_hidden=True)[1]
        raise LookupError(f"not rehydratable: {ref}")

    def _resume(self, lease: Lease) -> None:
        """FR-37.4: a retried attempt reloads the previous attempt's checkpoint through the caller's
        current authorization. Deleted, revoked or changed evidence is reported and stops the attempt;
        it is never reconstructed from a summary or an older manifest."""
        if lease.attempt <= 1:
            return
        with self.d.db.tenant_session(lease.scope) as s:
            self._require_read(s, lease)
            rows = s.execute(
                select(ContextManifestRow)
                .where(
                    ContextManifestRow.tenant_id == lease.scope.tenant_id,
                    ContextManifestRow.job_id == lease.job_id,
                    ContextManifestRow.node_id == lease.node_id,
                )
                .order_by(ContextManifestRow.created_at)
            ).scalars()
            prior = [r for r in rows if (r.manifest.get("attempt_id") or 0) < lease.attempt]
        if not prior or not prior[-1].manifest.get("checkpoint"):
            return
        last = prior[-1]
        cp = _checkpoint_from_json(last.manifest["checkpoint"])
        resolvable = [e for e in [*cp.kept, *cp.pointers] if _rehydratable(e.ref)]
        restored, missing = rehydrate(
            Checkpoint([], resolvable, cp.byte_budget), lambda r: self._resolve_entry(lease, r)
        )
        report = {
            "from_manifest_id": last.id,
            "from_attempt": last.manifest.get("attempt_id"),
            "checkpoint_digest": last.manifest["checkpoint"].get("digest"),
            "restored": [eid for eid, _ in restored],
            "missing": [list(m) for m in missing],
            "not_rehydratable": sorted(
                e.entry_id for e in [*cp.kept, *cp.pointers] if not _rehydratable(e.ref)
            ),
        }
        self._resume_report[lease.item_id] = report
        lost = [
            eid
            for eid, _ in missing
            if any(e.entry_id == eid and e.kind not in OFFLOADABLE_KINDS for e in [*cp.kept, *cp.pointers])
        ]
        if lost:
            raise StageFailure(
                "EVIDENCE_NO_LONGER_ACCESSIBLE", f"{lease.node_id}: {', '.join(sorted(lost))[:200]}"
            )

    def _artifact_sizes(self, lease: Lease, ids: Sequence[str]) -> dict[str, int]:
        with self.d.db.tenant_session(lease.scope) as s:
            rows = s.execute(
                select(Artifact.id, Artifact.size_bytes).where(
                    Artifact.tenant_id == lease.scope.tenant_id, Artifact.id.in_(list(ids))
                )
            ).all()
        return {i: int(n) for i, n in rows}

    def _handoff_manifest(self, lease: Lease, ports: Sequence[tuple[str, str, dict[str, Any]]]) -> None:
        """Upstream port results a stage consumes, bound by the digest of their canonical JSON."""
        pairs = []
        for kind, node, result in ports:
            blob = json.dumps(result, sort_keys=True, ensure_ascii=False).encode()
            ref = ContextRef(kind, f"{lease.job_id}:{node}", hashlib.sha256(blob).hexdigest(), len(blob))
            pairs.append((ref, blob))
        self._manifest(lease, [r for r, _ in pairs], [(r, b) for r, b in pairs])

    # ------------------------------------------------------------------ stages

    def stage_inspect(self, lease: Lease) -> StageOutput:
        self._authorize(lease, "pdf.inspect", f"{lease.job_id}:inspect", {})
        with tempfile.TemporaryDirectory(prefix="omniocr-in-") as tmp:
            path = Path(tmp) / "source"
            doc, art = self._source(lease, path)
            limits = self._limits(lease)
            bounds = [str(limits.max_pixels), str(limits.max_pages)]
            try:
                derivative = None
                if doc.media_type in office.OFFICE.values():
                    pdf = office.convert(
                        path,
                        doc.media_type,
                        self.d.sandbox,
                        self._limits(lease).max_file_bytes,
                        lambda: self.q.is_cancelled(lease),
                    )
                    path.write_bytes(pdf)
                    info = run_worker(["inspect", str(path), "application/pdf", *bounds], self.d.sandbox)
                    derivative = self._put(lease, pdf, "office_pdf", "application/pdf", art.id)
                else:
                    args = ["inspect", str(path), doc.media_type, *bounds]
                    info = run_worker(args, self.d.sandbox)
            except SandboxError as exc:
                raise StageFailure(exc.code, exc.detail) from exc
        count = int(info["page_count"])
        if any(int(i) >= count for i in lease.payload["options"].get("page_turns", {})):
            raise StageFailure("INVALID_TURN_PAGE", "page turn outside document")
        if any(int(i) >= count for i in lease.payload["options"].get("page_languages", {})):
            raise StageFailure("INVALID_LANGUAGE_PAGE", "language override outside document")
        if count == 0:
            raise StageFailure("PDF_EMPTY", "no pages")
        if count > self._limits(lease).max_pages:
            raise StageFailure("TOO_MANY_PAGES", f"{count} > {self._limits(lease).max_pages}")
        result = {
            "page_count": count,
            "pages": info["pages"],
            "has_text_layer": info.get("has_text_layer"),
            "media_type": doc.media_type,
            **(
                {
                    "office_pdf": {
                        "artifact_id": derivative.id,
                        "sha256": derivative.sha256,
                        "converter": "libreoffice-mac-v1",
                    }
                }
                if derivative
                else {}
            ),
            "signed": bool(info.get("signed")),
            "active_content": info.get("active_content"),
        }
        if all(p.get("failed") for p in info["pages"]):
            raise StageFailure("ALL_PAGES_FAILED", "no page could be parsed")

        def hook(s: Session, job: Job) -> None:
            d = s.execute(select(Document).where(Document.id == job.document_id)).scalar_one()
            d.page_count = count
            existing = {
                r.page_index for r in s.execute(select(PageRow).where(PageRow.job_id == job.id)).scalars()
            }
            for p in info["pages"]:
                if p["index"] in existing:
                    continue
                row = PageRow(id=new_id("pg"), tenant_id=job.tenant_id, job_id=job.id, page_index=p["index"])
                if p.get("failed"):
                    row.outcome, row.failure_reason = PageOutcome.FAILED.value, p["reason"][:200]
                else:
                    row.page_class, row.printed_label = p.get("page_class"), p.get("printed_label")
                s.add(row)

        return StageOutput(NodeStatus.SUCCEEDED, result, hook)

    def _checkpoints(self, lease: Lease, source_sha: str, dpi: int) -> dict[int, dict[str, Any]]:
        """Pages already rendered for this source/DPI by an earlier attempt (FR-02.4 resume)."""
        out: dict[int, dict[str, Any]] = {}
        with self.d.db.tenant_session(lease.scope) as s:
            rows = s.execute(select(PageRow).where(PageRow.job_id == lease.job_id)).scalars()
            for r in rows:
                meta = r.render_meta or {}
                opts = lease.payload["options"]
                if (meta.get("deskew") or {}).get("method") != opts.get("deskew_policy"):
                    continue
                if ((meta.get("deskew") or {}).get("recovery") or {}).get("method") != opts.get(
                    "scan_recovery_policy"
                ):
                    continue
                if meta.get("deskew"):
                    scan = DeskewReport.model_validate(meta["deskew"])
                    if scan.grids or scan.recovery_artifact_id:
                        derived = s.get(Artifact, self._ocr_variant(meta))
                        if (
                            not derived
                            or derived.kind
                            != ("ocr_scan_variant" if scan.recovery_artifact_id else "ocr_grid_variant")
                            or derived.purged_at
                            or derived.tombstoned_at
                            or derived.sha256 != scan.ocr_sha256
                            or derived.parent_artifact_id != r.render_artifact_id
                            or derived.job_id != lease.job_id
                        ):
                            continue
                    if scan.angle_ccw:
                        parent = s.get(Artifact, scan.original_artifact_id)
                        if (
                            not parent
                            or parent.tombstoned_at
                            or parent.sha256 != scan.original_sha256
                            or parent.job_id != lease.job_id
                        ):
                            continue
                if (meta.get("script") or {}).get("method") != opts.get("script_policy"):
                    continue
                if bool(meta.get("orientation")) != bool(opts.get("auto_orient")):
                    continue
                expected = opts.get("page_turns", {}).get(str(r.page_index), 0)
                if opts.get("auto_orient"):
                    report = OrientationReport.model_validate(meta["orientation"])
                    expected = report.clockwise or 0
                    if expected:
                        base = s.get(Artifact, meta.get("unturned_artifact_id"))
                        if not base or base.tombstoned_at or base.sha256 != report.original_sha256:
                            continue
                if (
                    r.render_artifact_id
                    and r.render_source_sha256 == source_sha
                    and meta.get("requested_dpi") == dpi
                    and meta.get("applied_turn", 0) == expected
                ):
                    a = s.execute(
                        select(Artifact).where(Artifact.id == r.render_artifact_id)
                    ).scalar_one_or_none()
                    if a is not None and a.tombstoned_at is None and a.sha256 == meta.get("sha256"):
                        out[r.page_index] = meta
        return out

    def _checkpoint(self, lease: Lease, page: dict[str, Any], source_sha: str) -> None:
        """Persist one rendered page while still holding the lease; a lost lease aborts the stage."""
        with self.d.db.tenant_session(lease.scope) as s:
            self.q.require_active(s, lease)
            row = s.execute(
                select(PageRow).where(PageRow.job_id == lease.job_id, PageRow.page_index == page["index"])
            ).scalar_one()
            row.render_artifact_id, row.width_px, row.height_px, row.render_dpi = (
                page["artifact_id"],
                page["width_px"],
                page["height_px"],
                page["dpi"],
            )
            row.render_meta = {k: v for k, v in page.items() if k != "checkpoint"}
            row.render_source_sha256 = source_sha
            row.content_class = page["content_class"]
            row.checkpointed_at = utcnow()

    def stage_render(self, lease: Lease) -> StageOutput:
        info = self._prev(lease, "inspect")
        with tempfile.TemporaryDirectory(prefix="omniocr-rd-") as tmp:
            src = Path(tmp) / "source"
            doc, art = self._source(lease, src)
            upload_sha = art.sha256
            if doc.media_type in office.OFFICE.values():
                src.unlink()
                ref = info.get("office_pdf")
                if not ref:
                    raise StageFailure("INVALID_HANDOFF", "missing Office projection")
                with self.d.db.tenant_session(lease.scope) as s:
                    self._require_read(s, lease)
                    repo = Repo(s, lease.scope)
                    target = repo.get(Artifact, ref["artifact_id"])
                    if (
                        target is None
                        or target.kind != "office_pdf"
                        or target.job_id != lease.job_id
                        or target.parent_artifact_id != art.id
                        or target.media_type != "application/pdf"
                        or target.sha256 != ref["sha256"]
                    ):
                        raise StageFailure("INVALID_HANDOFF", "Office projection changed")
                    art = self.d.store.copy_verified(repo, target.id, src, include_hidden=True)
                self._source_manifest(lease, art, src)
            dpi = int(lease.payload["options"]["dpi"])
            inspected = {p["index"]: p for p in info["pages"]}
            done = self._checkpoints(lease, art.sha256, dpi)
            limits = self._limits(lease)
            pages: list[dict[str, Any]] = []
            decoded_px = 0
            render_s = 0.0
            for i in range(int(info["page_count"])):
                if self.q.is_cancelled(lease):
                    raise LateResult(lease.item_id)
                inspected_page = inspected[i]
                if inspected_page.get("failed"):
                    pages.append({"index": i, "failed": True, "reason": inspected_page["reason"]})
                    continue
                remaining = limits.max_document_pixels - decoded_px
                page_limit = min(limits.max_pixels, remaining)
                if i in done and int(done[i]["width_px"]) * int(done[i]["height_px"]) <= page_limit:
                    decoded_px += int(done[i]["width_px"]) * int(done[i]["height_px"])
                    pages.append({**done[i], "checkpoint": "reused"})
                    continue
                # Skip an impossible render before dispatch. Check each page separately:
                # a smaller following page can still fit. The sandbox enforces the cap too.
                if art.media_type == "application/pdf":
                    min_pixels = math.ceil(inspected_page["width_pt"] / 2) * math.ceil(
                        inspected_page["height_pt"] / 2
                    )
                else:
                    min_pixels = inspected_page["width_px"] * inspected_page["height_px"]
                if min_pixels > page_limit:
                    reason = (
                        "PIXEL_BUDGET_EXCEEDED"
                        if min_pixels > limits.max_pixels
                        else "DOCUMENT_PIXEL_BUDGET_EXCEEDED"
                    )
                    pages.append({"index": i, "failed": True, "reason": reason})
                    continue
                if render_s >= limits.max_render_seconds:
                    pages.append({"index": i, "failed": True, "reason": "RENDER_TIME_BUDGET_EXCEEDED"})
                    continue
                started = time.monotonic()
                self._authorize(lease, "page.render", f"{lease.job_id}:render:{i}", {"page": i, "dpi": dpi})
                turn = lease.payload["options"].get("page_turns", {}).get(str(i), 0)
                auto = lease.payload["options"].get("auto_orient", False)
                deskew_method = lease.payload["options"].get("deskew_policy")
                recovery_method = lease.payload["options"].get("scan_recovery_policy")
                if recovery_method is not None and (
                    not deskew_method or recovery_method not in RECOVERY_METHODS
                ):
                    raise StageFailure("INVALID_HANDOFF", "unsupported recovery policy")
                if (deskew_method is not None or auto) and not self._scan_allowed(
                    lease.payload["options"]["engines"]
                ):
                    raise StageFailure("INVALID_HANDOFF", "unsupported scan engine")
                if deskew_method is not None and deskew_method != DESKEW_METHOD:
                    raise StageFailure("INVALID_HANDOFF", "unsupported deskew policy")
                render_op = RECOVERY_OPS[recovery_method] if recovery_method else "deskew"
                if render_op == "recover5" and lease.payload["options"].get("native_text") == "verify":
                    render_op = "recover5_hidden_v1"
                script_method = lease.payload["options"].get("script_policy")
                if script_method not in (None, SCRIPT_METHOD):
                    raise StageFailure("INVALID_HANDOFF", "unknown script policy")
                out = Path(tmp) / f"p{i}.png"
                try:
                    meta = run_worker(
                        [
                            "render",
                            str(src),
                            art.media_type,
                            str(i),
                            str(dpi),
                            str(page_limit),
                            str(out),
                            *(
                                ["auto"]
                                if auto
                                else [str(turn)]
                                if turn or script_method or deskew_method
                                else []
                            ),
                            *(["print_script"] if script_method else []),
                            *([render_op] if deskew_method else []),
                        ],
                        self.d.sandbox,
                    )
                except SandboxError as exc:
                    render_s += time.monotonic() - started
                    reason = exc.code
                    if remaining < limits.max_pixels and reason in {
                        "PIXEL_BUDGET_EXCEEDED",
                        "IMAGE_TOO_LARGE",
                    }:
                        reason = "DOCUMENT_PIXEL_BUDGET_EXCEEDED"
                    pages.append({"index": i, "failed": True, "reason": reason})
                    continue
                render_s += time.monotonic() - started
                pixels = int(meta["width_px"]) * int(meta["height_px"])
                if not 0 < pixels <= page_limit:
                    raise StageFailure("SANDBOX_PROTOCOL_VIOLATION", "render pixel budget")
                decoded_px += pixels
                script = None
                if script_method:
                    try:
                        script = ScriptReport.model_validate(meta.get("script")).model_dump(mode="json")
                    except ValueError as exc:
                        raise StageFailure("SANDBOX_PROTOCOL_VIOLATION", "script report") from exc
                probe = None
                if deskew_method:
                    try:
                        probe = DeskewProbe.model_validate(meta.get("deskew"))
                        if (probe.recovery.method if probe.recovery else None) != recovery_method:
                            raise ValueError("recovery policy mismatch")
                    except ValueError as exc:
                        raise StageFailure("SANDBOX_PROTOCOL_VIOLATION", "invalid deskew") from exc
                    if probe.size() != (meta["width_px"], meta["height_px"]) or bool(probe.angle_ccw) != bool(
                        meta.get("skew_path")
                    ):
                        raise StageFailure("SANDBOX_PROTOCOL_VIOLATION", "deskew dimensions")
                unturned = None
                orientation = None
                original_sha = None
                if auto:
                    try:
                        report = OrientationReport.model_validate(meta.get("orientation"))
                    except ValueError as err:
                        raise StageFailure("SANDBOX_PROTOCOL_VIOLATION", "orientation report") from err
                    turn = report.clockwise or 0
                    dims = (report.width, report.height)
                    rotated = (probe.width, probe.height) if probe else (meta["width_px"], meta["height_px"])
                    if rotated != (dims[::-1] if turn % 180 else dims):
                        raise StageFailure("SANDBOX_PROTOCOL_VIOLATION", "orientation dimensions")
                    if turn:
                        v0 = _sidecar(out, meta.get("unturned_path"), ".unturned.png")
                        baseline = self._put(lease, v0, "render_original", "image/png", art.id)
                        unturned = baseline.id
                        original_sha = baseline.sha256
                    orientation = report.model_dump(mode="json")
                prior = None
                if probe and probe.angle_ccw:
                    prior = self._put(
                        lease,
                        _sidecar(out, meta.get("skew_path"), ".skew.png"),
                        "render_original",
                        "image/png",
                        unturned or art.id,
                    )
                ra = self._put(
                    lease,
                    out,
                    "render",
                    "image/png",
                    parent_id=prior.id if prior else unturned or art.id,
                )
                grid_art = None
                # MinerU needs the ruling lines to localize its table blocks on the corrected page.
                if probe and probe.grids and lease.payload["options"]["engines"] == ["E01"]:
                    probe = probe.model_copy(update={"grids": 0})
                if probe and probe.grids:
                    grid_art = self._put(
                        lease,
                        _sidecar(out, meta.get("grid_path"), ".ocr.png"),
                        "ocr_grid_variant",
                        "image/png",
                        ra.id,
                    )
                recovered_art = None
                if probe and probe.recovery and probe.recovery.applied:
                    recovered_art = self._put(
                        lease,
                        _sidecar(out, meta.get("recovered_path"), ".recovered.png"),
                        "ocr_scan_variant",
                        "image/png",
                        ra.id,
                    )
                deskew = None
                if probe:
                    deskew = DeskewReport(
                        **probe.model_dump(),
                        original_artifact_id=prior.id if prior else None,
                        original_sha256=(prior or ra).sha256,
                        recovery_artifact_id=recovered_art.id if recovered_art else None,
                        ocr_sha256=grid_art.sha256
                        if grid_art
                        else recovered_art.sha256
                        if recovered_art
                        else None,
                    ).model_dump(mode="json")
                if orientation is not None:
                    orientation["original_sha256"] = original_sha or (prior or ra).sha256
                alpha_id = None
                if meta.get("alpha_path"):
                    alpha_id = self._put(
                        lease,
                        _sidecar(out, meta["alpha_path"], ".alpha.png"),
                        "render_alpha",
                        "image/png",
                        parent_id=art.id,
                    ).id
                ink_id = None
                if meta.get("ink_path"):
                    ink_id = self._put(
                        lease,
                        _sidecar(out, meta["ink_path"], ".ink.json"),
                        "cv_ink_regions",
                        "application/json",
                        ra.id,
                    ).id
                tables_id = None
                if meta.get("tables_path"):
                    tables_id = self._put(
                        lease,
                        _sidecar(out, meta["tables_path"], ".tables.json"),
                        "cv_ruled_tables",
                        "application/json",
                        ra.id,
                    ).id
                controls_id = None
                if meta.get("controls_path"):
                    controls_id = self._put(
                        lease,
                        _sidecar(out, meta["controls_path"], ".controls.json"),
                        "cv_form_controls",
                        "application/json",
                        ra.id,
                    ).id
                text_id = None
                if meta.get("text_path"):
                    text_id = self._put(
                        lease,
                        _sidecar(out, meta["text_path"], ".text.json"),
                        "native_text_layer",
                        "application/json",
                        ra.id,
                    ).id
                page = {
                    "index": i,
                    "artifact_id": ra.id,
                    "sha256": ra.sha256,
                    "width_px": meta["width_px"],
                    "height_px": meta["height_px"],
                    "dpi": meta["dpi"],
                    "requested_dpi": dpi,
                    "stats": {
                        **{key: meta.get(key) for key in ("grid_count", "ink_count", "median_ink_height")},
                        **{
                            key: (meta.get("content_metrics") or {}).get(key)
                            for key in ("contrast", "edge_variance", "ink")
                        },
                    },
                    "downsampled": bool(meta.get("downsampled")),
                    "rotation": meta["rotation"],
                    "applied_turn": turn,
                    **({"script": script} if script else {}),
                    **({"deskew": deskew} if deskew else {}),
                    **({"grid_artifact_id": grid_art.id} if grid_art else {}),
                    **({"orientation": orientation, "unturned_artifact_id": unturned} if auto else {}),
                    "pdf_points": meta["pdf_points"],
                    "cropbox": meta.get("cropbox"),
                    "mediabox": meta.get("mediabox"),
                    "page_to_px": meta.get("page_to_px"),
                    "decode": meta.get("decode"),
                    "alpha_artifact_id": alpha_id,
                    "ink_regions_artifact_id": ink_id,
                    "ink_regions_truncated": bool(meta.get("ink_truncated")),
                    "ruled_tables_artifact_id": tables_id,
                    "form_controls_artifact_id": controls_id,
                    "text_layer_artifact_id": text_id,
                    "content_class": meta["content_class"],
                    "checkpoint": "fresh",
                }
                self._checkpoint(lease, page, art.sha256)
                pages.append(page)
        ok = [p for p in pages if not p.get("failed")]
        if not ok:
            reasons = {p["reason"] for p in pages}
            if len(reasons) == 1:
                reason = reasons.pop()
                if reason in {"PIXEL_BUDGET_EXCEEDED", "DOCUMENT_PIXEL_BUDGET_EXCEEDED", "IMAGE_TOO_LARGE"}:
                    raise StageFailure(reason, "no page fits the pixel budget")
            raise StageFailure("ALL_PAGES_FAILED", "no page rendered")

        def hook(s: Session, job: Job) -> None:
            rows = {
                r.page_index: r for r in s.execute(select(PageRow).where(PageRow.job_id == job.id)).scalars()
            }
            for p in pages:
                row = rows[p["index"]]
                if p.get("failed"):
                    row.outcome, row.failure_reason = PageOutcome.FAILED.value, p["reason"]

        status = NodeStatus.SUCCEEDED if len(ok) == len(pages) else NodeStatus.PARTIAL
        return StageOutput(status, {"pages": pages, "source_sha256": upload_sha}, hook)

    def _ocr_prepare(
        self,
        lease: Lease,
        p: dict[str, Any],
        art: Artifact,
        img: Path,
        engine_id: str,
        opts: dict[str, Any],
        source_sha256: str,
    ) -> _OcrCall:
        if self.q.is_cancelled(lease):
            raise LateResult(lease.item_id)
        key = f"{lease.job_id}:ocr:{p['index']}:{engine_id}"
        if lease.node_id != lease.stage:
            key += f"@{lease.node_id}"
        grant = self._authorize(lease, "ocr.recognize", key, {"page": p["index"], "engine": engine_id})
        provider = self.d.providers.get(engine_id)
        call = _OcrCall(engine_id, {"engine": engine_id}, provider, call_key=key)
        if provider is None:
            call.entry.update(status="failed", error="ENGINE_UNAVAILABLE")
            return call
        assert self.d.breakers is not None
        version = provider.version()
        spacing_version = _spacing_version(engine_id, opts)
        call.pinned_version = version
        variant = "original"
        if p.get("orientation") and p.get("applied_turn"):
            variant = f"{p['orientation']['method']}-cw{p['applied_turn']}"
        if p.get("deskew") and p["deskew"]["angle_ccw"]:
            variant += f"|{DESKEW_METHOD}@{p['deskew']['angle_ccw']}"
        if (p.get("deskew") or {}).get("recovery_artifact_id"):
            recovery = p["deskew"]["recovery"]
            variant += "|" + recovery["method"] + "@" + recovery["reason"]
            if recovery["red_pixels"] and recovery["length"]:
                variant += ":stamp"
        if p.get("grid_artifact_id"):
            variant += "|cv24-closed-grid-v1"
        if engine_id == "E01" and p["dpi"] is None:
            variant = IMAGE_VARIANT if variant == "original" else f"{variant}+{IMAGE_VARIANT}"
        call.page_in = PageInput(
            img,
            p["width_px"],
            p["height_px"],
            p["dpi"],
            p["index"],
            source_sha256,
            opts["languages"],
            input_variant=variant,
            mixed_contract_spacing=spacing_version == SPACING_VERSION,
        )
        breaker = self.d.breakers.get(engine_id)
        params = {"languages": opts["languages"], "dpi": p["dpi"], "variant": variant}
        if engine_id == "E02":
            params["contract"] = GLM_CONTRACT
        if spacing_version:
            params["word_spacing"] = spacing_version
        call.manifest_id = self._receipts[lease.item_id][-1][0]
        call.raster = RasterInput.describe(call.page_in, art.sha256, art.size_bytes)
        rfp = request_fingerprint("ocr.recognize", engine_id, version, params)
        # The rendered image alone cannot identify the document or physical
        # page. Bind cache reuse to the same complete input as the send receipt.
        digest = call.raster.digest(rfp)
        if version:
            call.ckey = CacheKey(
                lease.scope.tenant_id,
                lease.scope.workspace_id,
                "recognize",
                source_sha256,
                digest,
                art.data_class,
            )
        inv = self._ledger().begin(
            lease,
            key=work_key(
                lease.scope, lease.job_id, lease.node_id, f"page:{p['index']}:{engine_id}", art.sha256
            ),
            request_fp=rfp,
            receipt_only=grant.receipt_only,
            tool="ocr.recognize",
            provider=engine_id,
            delivery="remote" if getattr(provider, "remote", False) else "local",
        )
        call.inv = inv
        call.entry["invocation_id"] = inv.invocation_id
        try:
            if inv.blocked:
                raise EngineError(EngineErrorCode.TIMEOUT, inv.blocked)
            if inv.reuse_artifact_id:
                call.res, call.raw_id = self._load_engine_result(lease, inv.reuse_artifact_id)
                call.entry["reused_invocation"] = inv.reused_from
                return call
            cached = self.d.ocr_cache.get(call.ckey) if call.ckey else None
            call.entry["cache"] = "hit" if cached is not None else "miss"
            if cached is not None:
                call.entry["warnings"] = check_result(cached, call.page_in, provider.capabilities(), version)
                call.res = cached
                return call
            if not breaker.allow():
                raise EngineError(EngineErrorCode.CIRCUIT_OPEN, breaker.state.value)
            artifact_id = art.id
            ledger = self._ledger()
            call.start_send = lambda: ledger.sent(lease, inv.invocation_id, digest, [artifact_id])
        except EngineError as exc:
            call.error = exc
        return call

    def _ocr_finish(
        self, lease: Lease, p: dict[str, Any], art: Artifact, call: _OcrCall, cands: list[dict[str, Any]]
    ) -> dict[str, Any]:
        entry = call.entry
        provider = call.provider
        if provider is None:
            return entry
        assert self.d.breakers is not None
        breaker = self.d.breakers.get(call.engine_id)
        if call.crash is not None:
            raise call.crash
        if call.called:
            if call.error is not None:
                breaker.record_failure(call.error)
            else:
                assert call.res is not None
                entry["warnings"] = call.warnings
                breaker.record_success()
        if call.error is not None:
            exc = call.error
            if call.inv.blocked:
                entry.update(status="failed", error=call.inv.blocked, health=breaker.state.value)
            else:
                self._settle_failure(lease, call.inv.invocation_id, provider, exc)
                code = (
                    "UNKNOWN_DELIVERY"
                    if getattr(provider, "remote", False) and exc.code is EngineErrorCode.TIMEOUT
                    else exc.code.value
                )
                entry.update(status="failed", error=code, health=breaker.state.value)
            self._tool_result(
                lease,
                call.call_key,
                ToolResult(
                    "failed",
                    invocation_id=call.inv.invocation_id,
                    reason_code=entry["error"],
                    retryable=exc.code in TRANSIENT
                    and not call.inv.blocked
                    and entry["error"] != "UNKNOWN_DELIVERY",
                    billable_units=TOOL_COST.get("ocr.recognize", 0) if call.called else 0,
                    elapsed_ms=call.elapsed_ms,
                    truncated=exc.code is EngineErrorCode.TRUNCATED,
                ),
            )
            return entry
        res = call.res
        assert res is not None
        raw_id = call.raw_id
        result_ref: str | None = None
        if raw_id is None:
            raw = self._put(lease, res.raw_payload, "raw_response", res.raw_media_type, parent_id=art.id)
            raw_id = raw.id
            result_art = self._put(
                lease,
                _engine_result_json(
                    res,
                    raw_id,
                    p["index"],
                    None,
                    call.page_in.input_variant
                    if call.page_in and call.page_in.input_variant != "original"
                    else "none",
                    raster=call.raster,
                    invocation_id=call.inv.invocation_id,
                    input_id=art.id,
                    manifest_id=call.manifest_id,
                ),
                "engine_result",
                "application/json",
                parent_id=art.id,
            )
            result_ref = result_art.id
            if entry.get("cache") == "hit":
                self._ledger().cached(lease, call.inv.invocation_id, result_art.id, [art.id])
            else:
                self._ledger().succeeded(lease, call.inv.invocation_id, result_art.id, 1)
                if call.ckey is not None:
                    self.d.ocr_cache.put(call.ckey, res)
        attempt = new_id("att")
        ids: list[str] = []
        for o in res.observations:
            cid = new_id("cand")
            parent = ids[o.parent_index] if o.parent_index is not None else None
            c = Candidate(
                candidate_id=cid,
                engine_id=res.engine_id,
                engine_version=res.engine_version,
                attempt_id=attempt,
                page_index=p["index"],
                granularity=o.granularity,
                text=o.text,
                polygon=o.polygon,
                localization="native" if o.polygon else "unavailable",
                native_scores=[
                    NativeScore(engine_id=res.engine_id, name=n, value=v, scale=sc)
                    for n, v, sc in o.native_scores
                ],
                raw_artifact_id=raw_id,
            )
            ids.append(cid)
            cands.append(
                {
                    "page_index": p["index"],
                    "engine_id": res.engine_id,
                    "attempt_id": attempt,
                    "parent": parent,
                    "data": c.model_dump(mode="json"),
                }
            )
        cells = [
            (ids[o.parent_index], ids[i], *o.cell_position)
            for i, o in enumerate(res.observations)
            if o.parent_index is not None and o.cell_position is not None
        ]
        if cells:
            entry["table_cells"] = cells
        if res.visual_regions:
            entry["visual_regions"] = [v.model_dump(mode="json") for v in res.visual_regions]
        if res.engine_id == "E09" and call.page_in is not None:
            alerts = amount_alerts(call.page_in.image_path, res.observations)
            if alerts:
                entry["amount_digit_alerts"] = [ids[i] for i in alerts]
        entry.update(
            status="ok",
            raw_artifact_id=raw_id,
            scope=res.scope,
            engine_version=res.engine_version,
            lineage=res.lineage,
            observations=len(res.observations),
        )
        self._tool_result(
            lease,
            call.call_key,
            ToolResult(
                "ok",
                invocation_id=call.inv.invocation_id,
                evidence_refs=(f"attempt:{attempt}",),
                artifact_refs=tuple(r for r in (raw_id, result_ref) if r),
                billable_units=TOOL_COST.get("ocr.recognize", 0) if call.called else 0,
                elapsed_ms=call.elapsed_ms,
            ),
        )
        return entry

    def _native_text(
        self,
        lease: Lease,
        p: dict[str, Any],
        cands: list[dict[str, Any]],
    ) -> tuple[dict[str, Any] | None, bool]:
        """FR-02.2: a trusted PDF text layer becomes line candidates of the NATIVE_ENGINE lineage."""
        art, blob = self._read_artifact(lease, p["text_layer_artifact_id"])
        if art.kind != "native_text_layer":
            raise ContextViolation("CONTEXT_ACCESS_DENIED", "unexpected text layer artifact")
        layer = json.loads(blob)
        # Preserve the original sidecar and its receipt, but never vote with a partial text layer.
        if layer.get("truncated"):
            return None, True
        lines = layer.get("lines") or []
        if not lines:
            return None, False
        attempt = new_id("att")
        for ln in lines:
            c = Candidate(
                candidate_id=new_id("cand"),
                engine_id=NATIVE_ENGINE,
                engine_version=NATIVE_VERSION,
                attempt_id=attempt,
                page_index=p["index"],
                granularity="line",
                text=str(ln["text"]),
                polygon=[(float(x), float(y)) for x, y in ln["polygon"]],
                localization="native",
                native_scores=[],
                raw_artifact_id=art.id,
            )
            cands.append(
                {
                    "page_index": p["index"],
                    "engine_id": NATIVE_ENGINE,
                    "attempt_id": attempt,
                    "parent": None,
                    "data": c.model_dump(mode="json"),
                }
            )
        return {
            "engine": NATIVE_ENGINE,
            "status": "ok",
            "raw_artifact_id": art.id,
            "scope": "offline_real",
            "engine_version": NATIVE_VERSION,
            "lineage": NATIVE_LINEAGE,
            "observations": len(lines),
        }, False

    def _retry_scope(self, lease: Lease, render: dict[str, Any]) -> dict[int, tuple[set[str], int]]:
        """Verify the frozen decision against the original render and the triggering attempt."""
        with self.d.db.tenant_session(lease.scope) as s:
            plan = self._plan(s, self._job(s, lease))
            delta = plan.delta_for(lease.node_id)
            if (
                not delta
                or not delta.retry_targets
                or lease.payload.get("plan_digest") != plan.digest
                or lease.payload.get("successor_of") != "recognize"
                or lease.payload.get("required") is not False
            ):
                raise StageFailure("INVALID_HANDOFF", "missing pinned retry")
            if lease.attempt > 1:
                previous = s.scalar(
                    select(WorkItem).where(
                        WorkItem.job_id == lease.job_id,
                        WorkItem.node_id == lease.node_id,
                        WorkItem.attempt == 1,
                    )
                )
                if (
                    lease.attempt != 2
                    or not previous
                    or previous.status != "failed"
                    or previous.error_code != "LEASE_EXPIRED"
                    or previous.payload != lease.payload
                ):
                    raise StageFailure("INVALID_HANDOFF", "invalid retry takeover")
            parent = s.scalar(
                select(WorkItem).where(
                    WorkItem.job_id == lease.job_id,
                    WorkItem.id == delta.triggering_result_id,
                    WorkItem.node_id == "recognize",
                    WorkItem.status == "partial",
                )
            )
            if (
                parent is None
                or not parent.result
                or parent.payload.get("options") != lease.payload.get("options")
                or parent.payload.get("config_snapshot") != lease.payload.get("config_snapshot")
            ):
                raise StageFailure("INVALID_HANDOFF", "retry inputs changed")
            computed = _retry_delta(delta.base_plan_revision, parent.id, parent.result["engines"], render)
            pages = sorted({t.page_index for t in delta.retry_targets})
            target_pages = lease.payload.get("target_pages")
            if (
                computed != delta
                or target_pages != pages
                or any(type(i) is not int for i in target_pages)
                or lease.payload.get("delta") != json.loads(json.dumps(delta.to_json()))
            ):
                raise StageFailure("INVALID_HANDOFF", "retry targets changed")
            return {
                i: (
                    {t.engine for t in delta.retry_targets if t.page_index == i},
                    parent.result["routes"][str(i)]["calls_after"],
                )
                for i in pages
            }

    def _local_reserve_ready(self, lease: Lease, engine: str, page: int, source: str, raster: str) -> bool:
        from omniocr.engines.ppv5 import MobileCPU
        from omniocr.engines.tesseract import TesseractCliProvider

        assert self.d.breakers is not None and self.d.kill is not None
        mobile, ocr = self.d.providers.get("E10"), self.d.providers.get("E09")
        if (
            not isinstance(mobile, MobileCPU)
            or not isinstance(ocr, TesseractCliProvider)
            or any(getattr(p, "remote", False) for p in (mobile, ocr))
            or self.d.kill.engaged("engine", engine, lease.scope.tenant_id) is not None
        ):
            return False
        if engine == "E10" and not mobile.permits_input(page, source, raster):
            return False
        return self.d.breakers.get(engine).routable_state().value in {"configured", "ready", "degraded"}

    def stage_recognize(self, lease: Lease) -> StageOutput:
        is_retry = lease.node_id != lease.stage
        if is_retry:
            render = self._prev(lease, "render", record=False)
            retry_scope = self._retry_scope(lease, render)
            render = _scoped_pages(render, retry_scope)
            inspect = _scoped_pages(self._prev(lease, "inspect", record=False), retry_scope)
            self._handoff_manifest(lease, [("handoff", "render", render), ("handoff", "inspect", inspect)])
        else:
            if "target_pages" in lease.payload or "successor_of" in lease.payload:
                raise StageFailure("INVALID_HANDOFF", "unexpected target override")
            retry_scope = {}
            render = self._prev(lease, "render")
            inspect = self._prev(lease, "inspect")
        opts = lease.payload["options"]
        mode = opts.get("mode", "balanced")
        page_class = {
            p["index"]: p.get("page_class", "unknown") for p in inspect["pages"] if not p.get("failed")
        }
        trust = {p["index"]: p.get("text_layer_trust") for p in inspect["pages"] if not p.get("failed")}
        hidden_text = {
            p["index"] for p in inspect["pages"] if "invisible_text_layer" in (p.get("class_reasons") or [])
        }
        cands: list[dict[str, Any]] = []
        summary: dict[str, dict[str, Any]] = {}
        routes: dict[str, dict[str, Any]] = {}
        assert self.d.breakers is not None
        refs = [
            ContextRef("render", variant_id, p["deskew"]["ocr_sha256"])
            if (variant_id := self._ocr_variant(p))
            else ContextRef("render", p["artifact_id"], p["sha256"])
            for p in render["pages"]
            if not p.get("failed")
        ]
        sizes = self._artifact_sizes(lease, [r.ref_id for r in refs])
        # Budget check before any engine call: an input set that cannot travel together is never sent.
        self._assemble_inputs(
            lease,
            self._stage_items(
                [
                    ContextRef(r.kind, r.ref_id, r.sha256, sizes.get(r.ref_id), "untrusted_document")
                    for r in refs
                ],
                (),
                (),
            ),
        )
        pair_pages = opts.get("page_parallelism") == 2 and not is_retry
        if pair_pages:
            with self.d.db.tenant_session(lease.scope) as s:
                plan = self._plan(s, self._require_read(s, lease))
            if (
                plan.pattern != "fan_out_join"
                or list(plan.engines) != opts["engines"]
                or len(plan.engines) != 1
                or plan.engines[0] not in {"E09", "E10", "FIXTURE"}
                or getattr(self.d.providers.get(plan.engines[0]), "remote", False)
            ):
                raise StageFailure("INVALID_PLAN", "page parallelism requires a pinned local reader")
            pair_pages = min(self.d.profile.concurrency.global_, self.d.profile.concurrency.cpu_pool) >= 2

        pending: list[tuple[dict[str, Any], Artifact, _OcrCall]] = []

        def flush() -> None:
            if not pending:
                return
            sending = [call for _, _, call in pending if call.start_send is not None]
            _dispatch_wave(sending, self.d.engine_timeout_s)
            if pair_pages and len(sending) == 2 and all(call.called for call in sending):
                a, b = (page["index"] for page, _, _ in pending)
                routes[str(a)]["notes"].append(f"page_peer:{b}")
                routes[str(b)]["notes"].append(f"page_peer:{a}")
            # Preserve successful receipts if a peer dies. Completion order
            # never decides candidate order and only the stage commits them.
            for page, source, call in sorted(pending, key=lambda entry: entry[2].crash is not None):
                summary.setdefault(str(page["index"]), {})[call.engine_id] = self._ocr_finish(
                    lease, page, source, call, cands
                )
            pending.clear()

        # A paired local call may retain one page until its peer arrives.
        # Ordinary jobs release every private copy before loading the next.
        pages = (p for p in render["pages"] if not p.get("failed"))
        with ExitStack() as files:
            for p, expected in zip(pages, refs, strict=True):
                manual = str(p["index"]) in opts.get("page_languages", {})
                layer_enabled = not manual and opts.get("native_text") in ("auto", "verify")
                pairable = pair_pages and p["width_px"] * p["height_px"] <= 6_000_000
                if pending and (
                    not pairable
                    or pending[0][1].sha256 == expected.sha256
                    or (layer_enabled and trust.get(p["index"]) == "trusted")
                ):
                    flush()
                if not pending:
                    files.close()
                tmp = files.enter_context(tempfile.TemporaryDirectory(prefix="omniocr-rc-"))
                img = Path(tmp) / f"p{p['index']}.png"
                art = self._copy_render(lease, expected, img, p if self._ocr_variant(p) else None)
                native, layer_truncated = (
                    self._native_text(lease, p, cands)
                    if not is_retry
                    and layer_enabled
                    and trust.get(p["index"]) == "trusted"
                    and p.get("text_layer_artifact_id")
                    else (None, False)
                )
                stats = p.get("stats") or {}
                grid = bool(stats.get("grid_count"))
                detail = p.get("content_class") != "blank" and (
                    (stats.get("contrast") is not None and stats["contrast"] < 75)
                    or (stats.get("median_ink_height") is not None and stats["median_ink_height"] < 18)
                )
                page_opts = _language_options(opts, p)
                # A trusted text layer is a second source when verification is requested.
                # Manual page OCR and retries still cannot add a second native vote.
                via_ocr = (
                    native is None
                    or page_class.get(p["index"]) != "native"
                    or opts.get("native_text") == "verify"
                )
                analysis = {
                    **(
                        {
                            "deskew": {
                                k: v
                                for k, v in p["deskew"].items()
                                if k
                                not in (
                                    "original_sha256",
                                    "original_artifact_id",
                                    "ocr_sha256",
                                    "recovery_artifact_id",
                                )
                            }
                        }
                        if p.get("deskew")
                        else {}
                    ),
                    **(
                        {"language": page_opts["languages"], "manual_language": manual}
                        if via_ocr
                        and local_cpu_engines(opts["engines"])
                        and page_opts["languages"] in {"chi_sim", "chi_sim+eng", "eng+chi_sim", "eng"}
                        else {}
                    ),
                    **({"script": p["script"]} if p.get("script") and via_ocr and not manual else {}),
                    "page_class": page_class.get(p["index"], "unknown"),
                    "layer": trust.get(p["index"]),
                    "layer_enabled": layer_enabled,
                    **({"layer_truncated": True} if layer_truncated else {}),
                    "hidden_text": p["index"] in hidden_text,
                    "width_px": p["width_px"],
                    "height_px": p["height_px"],
                    "dpi": p["dpi"],
                    "requested_dpi": p["requested_dpi"],
                    "controls": bool(p.get("form_controls_artifact_id")),
                    "content": p["content_class"],
                    "stats": stats,
                    "strategy": "table"
                    if grid
                    else "detail"
                    if detail
                    else "hybrid"
                    if native
                    else "standard",
                }
                if native is not None:
                    summary.setdefault(str(p["index"]), {})[NATIVE_ENGINE] = native
                    if not via_ocr:
                        routes[str(p["index"])] = RouteDecision(
                            p["index"],
                            mode,
                            "native_text",
                            [],
                            [(e, "native_text_layer") for e in opts["engines"]],
                            "native_text_layer",
                            0,
                            0,
                            notes=["text_layer:trusted"],
                        ).to_json() | {"analysis": analysis | {"strategy": "native"}}
                        continue
                aspect = max(p["width_px"], p["height_px"]) / min(p["width_px"], p["height_px"])
                family, why = classify(
                    PageSignals(
                        page_class=page_class.get(p["index"], "unknown"),
                        content_class=p.get("content_class"),
                        aspect_ratio=aspect,
                        table_grid=grid if stats.get("grid_count") is not None else None,
                        form_controls=True if p.get("form_controls_artifact_id") else None,
                    )
                )
                views = []
                killed: dict[str, str] = {}
                allowed, prior_calls = retry_scope.get(p["index"], (set(opts["engines"]), 0))
                order = opts["engines"]
                if set(order) == {"E09", "E10"} and mode in {"fast", "balanced"}:
                    # Text layer routing already ran. Prefer the local Chinese
                    # recognizer for Chinese scans, preserving the alternate.
                    order = (
                        ["E10", "E09"]
                        if prefer_mobile(page_opts["languages"], grid=grid, detail=detail)
                        else ["E09", "E10"]
                    )
                for rank, eid in enumerate(order):
                    if eid not in allowed:
                        continue
                    prov = self.d.providers.get(eid)
                    if prov is None:
                        views.append(EngineView(eid, "unavailable", frozenset(), rank))
                        continue
                    assert self.d.kill is not None
                    ks = self.d.kill.engaged("engine", eid, lease.scope.tenant_id)
                    if ks is not None:
                        killed[eid] = ks
                        views.append(EngineView(eid, "disabled", frozenset(), rank))
                        continue
                    caps = prov.capabilities()
                    permits = getattr(prov, "permits_input", None)
                    views.append(
                        EngineView(
                            eid,
                            self.d.breakers.get(eid).routable_state().value,
                            routing_capabilities(caps),
                            rank,
                            input_allowed=permits is None
                            or permits(p["index"], render["source_sha256"], art.sha256),
                        )
                    )
                decision = route_page(
                    p["index"],
                    mode,
                    family,
                    views,
                    calls_used=prior_calls,
                    preferred_capabilities=(
                        ("table",)
                        if grid
                        else ("recognize_regions",)
                        if detail
                        # Native text is handled separately above, never by a raster provider.
                        else tuple(c for c in PROFILES[family].preferred_capabilities if c != "native_text")
                    ),
                )
                if set(opts["engines"]) == LOCAL_PAIR and not prior_calls:
                    if len(decision.selected) == 2:
                        decision.notes.append("cpu:parallel")
                    elif len(decision.selected) == 1:
                        if any(why.startswith("mode:") for _, why in decision.rejected):
                            decision.notes.append(
                                "cpu:table"
                                if grid and decision.selected == ["E10"]
                                else "cpu:chinese"
                                if decision.selected == ["E10"]
                                else "cpu:detail"
                                if detail
                                else "cpu:english"
                            )
                        else:
                            decision.notes.append("cpu:limited")
                local_glm = self.d.providers.get("E02")
                if isinstance(local_glm, ContractGLM) and ("E02", "outside_input_scope") in decision.rejected:
                    # Preserve the planner rejection for replay. Only annotate
                    # previously bound pages when a scope stops mid-batch.
                    binding = local_glm.grant.pages.get(render["source_sha256"], {})
                    if binding.get(str(p["index"])) == art.sha256 and not local_glm.active():
                        decision.notes.append("E02:scope_inactive")
                    elif local_glm.permits_band(
                        p["index"], render["source_sha256"], art.sha256
                    ) or local_glm.permits_date_band(p["index"], render["source_sha256"], art.sha256):
                        decision.notes.append("E02:regional_only")
                decision.notes.extend(f"family:{w}" for w in why)
                batches = waves(
                    decision.selected,
                    _wave_width(self.d.profile, decision.selected, p["width_px"] * p["height_px"]),
                )
                routes[str(p["index"])] = decision.to_json() | {"waves": batches, "analysis": analysis}
                for eid, why_not in decision.rejected:
                    if why_not.startswith("health:"):
                        state = why_not.split(":", 1)[1]
                        err = (
                            "ENGINE_UNAVAILABLE"
                            if state == "unavailable"
                            else (
                                EngineErrorCode.CIRCUIT_OPEN.value
                                if state == "open"
                                else EngineErrorCode.DISABLED.value
                            )
                        )
                        if eid in killed:
                            err = f"KILL_SWITCH:{killed[eid]}"
                        summary.setdefault(str(p["index"]), {})[eid] = {
                            "engine": eid,
                            "status": "failed",
                            "error": err,
                            "health": None if state == "unavailable" else state,
                        }
                for wave in batches:
                    calls = [
                        self._ocr_prepare(lease, p, art, img, eid, page_opts, render["source_sha256"])
                        for eid in wave
                    ]
                    pending.extend((p, art, call) for call in calls)
                    if not pairable or len(pending) >= 2:
                        flush()
                if (
                    not is_retry
                    and self.d.profile.name in {"cpu", "authorized-existing"}
                    and set(opts["engines"]) == LOCAL_PAIR
                ):
                    key = str(p["index"])
                    reserve = reserve_reader(decision, summary.get(key, {}), p.get("content_class"))
                    if reserve and self._local_reserve_ready(
                        lease, reserve, p["index"], render["source_sha256"], art.sha256
                    ):
                        # Same page and immutable raster. Use the normal broker, ledger,
                        # evidence receipt and cancellation path for this second wave.
                        extra = self._ocr_prepare(
                            lease, p, art, img, reserve, page_opts, render["source_sha256"]
                        )
                        pending.append((p, art, extra))
                        flush()
                        routes[key].update(
                            selected=[*decision.selected, reserve],
                            waves=[*batches, [reserve]],
                            rejected=[],
                            calls_after=decision.calls_after + 1,
                            route_reason=f"{decision.route_reason}:reserve:{reserve}",
                            notes=[*decision.notes, "cpu_reserve"],
                        )
            flush()
        any_ok = any(e["status"] == "ok" for pg in summary.values() for e in pg.values())
        if not summary:
            raise StageFailure("NO_ROUTABLE_ENGINE", json.dumps(routes)[:200])
        if not any_ok:
            errors = {e.get("error") for pg in summary.values() for e in pg.values()}
            transient = {c.value for c in TRANSIENT} | {EngineErrorCode.CIRCUIT_OPEN.value}
            code = "ALL_ENGINES_FAILED" if errors & transient else "ALL_ENGINES_REJECTED"
            if EngineErrorCode.MEMORY_LIMIT.value in errors:
                # Do not repeat a memory-intensive page automatically, even when
                # another engine in the same wave returned a transient error.
                code = EngineErrorCode.MEMORY_LIMIT.value
            raise _RecognitionFailure(code, summary)

        for candidate in cands:
            candidate["data"]["parent_candidate_id"] = candidate["parent"]
        try:
            seal_observations(render, summary, [c["data"] for c in cands])
        except InvalidHandoff as exc:
            raise StageFailure("INVALID_HANDOFF", str(exc)) from exc
        successor = self._recognize_successor(lease, summary, render)

        def hook(s: Session, job: Job) -> None:
            if successor is not None:
                successor(s, job)
            for c in cands:
                data = dict(c["data"])
                s.add(
                    CandidateRow(
                        id=data["candidate_id"],
                        tenant_id=job.tenant_id,
                        job_id=job.id,
                        page_index=c["page_index"],
                        engine_id=c["engine_id"],
                        attempt_id=c["attempt_id"],
                        data=data,
                    )
                )

        partial = any(e["status"] != "ok" for pg in summary.values() for e in pg.values())
        return StageOutput(
            NodeStatus.PARTIAL if partial else NodeStatus.SUCCEEDED,
            {"engines": summary, "routes": routes},
            hook,
        )

    def _recognize_successor(
        self, lease: Lease, summary: dict[str, dict[str, Any]], render: dict[str, Any]
    ) -> Hook | None:
        """FR-38.2: pages that no engine read because of a transient failure get one appended successor
        node that re-recognizes only those pages. The base result stays as recorded; downstream nodes wait
        for the successor and see both. Only the coordinator appends, inside the completing transaction."""
        if lease.node_id != lease.stage:
            return None

        def hook(s: Session, job: Job) -> None:
            base = self._plan(s, job)
            delta = _retry_delta(base.revision, lease.item_id, summary, render)
            if not delta:
                return
            pages = sorted({t.page_index for t in delta.retry_targets})
            # Leave a grant for each mandatory downstream stage even on a partial job.
            required = sum(
                TOOL_COST[t]
                for t in (
                    "ir.reconcile",
                    "ir.ground",
                    "extract.fields",
                    "ir.verify",
                    "repair.diagnose",
                    "revision.commit",
                )
            )
            if budget_outstanding(s, job.id) + delta.proposed_budget + required > job.budget_units:
                emit(
                    s,
                    job.tenant_id,
                    job.id,
                    "plan.successor_refused",
                    {"reason": "insufficient_retry_budget", "pages": pages},
                )
                return
            reasons = sorted({t.reason for t in delta.retry_targets})
            try:
                nxt = append_successor(base, delta)
            except InvalidPlan as exc:
                emit(s, job.tenant_id, job.id, "plan.successor_refused", {"reason": str(exc)[:200]})
                return
            row = PlanRevisionRow(
                id=new_id("plan"),
                tenant_id=job.tenant_id,
                job_id=job.id,
                revision=nxt.revision,
                plan=nxt.to_json(),
                digest=nxt.digest,
            )
            s.add(row)
            s.flush()
            job.plan_revision_id = row.id
            node = nxt.nodes[-1]
            env = work_envelope(
                nxt, node, lease.payload["options"], job, lease.payload.get("config_snapshot")
            )
            env |= {
                "successor_of": lease.node_id,
                "target_pages": pages,
                "required": False,
                "delay_s": SUCCESSOR_DELAY_S,
                "delta": delta.to_json(),
                "trigger_reasons": reasons,
            }
            enqueue_nodes(s, job, [(node.node_id, node.stage, list(node.depends_on), env)])
            item = s.execute(
                select(WorkItem).where(WorkItem.job_id == job.id, WorkItem.node_id == node.node_id)
            ).scalar_one()
            # One takeover for a lost lease. A reserved page cannot dispatch again.
            item.max_attempts = 2
            emit(
                s,
                job.tenant_id,
                job.id,
                "plan.successor_appended",
                {
                    "revision": nxt.revision,
                    "node_id": node.node_id,
                    "pages": pages,
                    "reason_code": delta.reason_code,
                    "plan_digest": nxt.digest,
                },
            )

        return hook

    @staticmethod
    def _original_candidates(
        rows: Sequence[CandidateRow], render: dict[str, Any], recog: dict[str, Any]
    ) -> list[dict[str, Any]]:
        data = []
        for r in rows:
            if "repair_attempt_id" in r.data:
                continue
            if r.purged_at or (r.id, r.engine_id, r.page_index, r.attempt_id) != tuple(
                r.data.get(k) for k in ("candidate_id", "engine_id", "page_index", "attempt_id")
            ):
                raise StageFailure("INVALID_HANDOFF", "invalid OCR candidate binding")
            data.append(dict(r.data))
        try:
            return check_observations(render, recog["engines"], data)
        except InvalidHandoff as exc:
            raise StageFailure("INVALID_HANDOFF", str(exc)) from exc

    def stage_reconcile(self, lease: Lease) -> StageOutput:
        self._authorize(lease, "ir.reconcile", f"{lease.job_id}:reconcile", {})
        render = self._prev(lease, "render")
        recog = self._prev(lease, "recognize")
        with self.d.db.tenant_session(lease.scope) as s:
            job = self._job(s, lease)
            rows = (
                s.execute(
                    select(CandidateRow)
                    .where(CandidateRow.job_id == job.id)
                    .order_by(CandidateRow.page_index, CandidateRow.created_at)
                )
                .scalars()
                .all()
            )
            cand_data = self._original_candidates(rows, render, recog)
            doc_id = job.document_id
        inspect = self._prev(lease, "inspect")
        opts = lease.payload["options"]
        initial = body_route.first_read(opts, cand_data) if opts.get("body_rules") else None
        report: list[dict[str, Any]] = []
        rev = reconcile(
            doc_id,
            render,
            recog,
            cand_data,
            _fusion_engines(opts, recog),
            inspect,
            opts.get("mode", "balanced"),
            report,
            controls=self._form_controls(lease, render),
            native_groups=self._native_groups(lease, render, cand_data),
        )
        rev, tables = self._attach_tables(lease, rev, render)
        rev = attach_provider_tables(rev, recog, tables, opts.get("mode") == "compare")
        blob = json.dumps(rev.model_dump(mode="json"), ensure_ascii=False, sort_keys=True).encode()
        with self.d.db.tenant_session(lease.scope) as s:
            source_id = self._job_document(s, lease).source_artifact_id
        art = self._put(lease, blob, "draft_ir", "application/json", parent_id=source_id)
        fusion = self._put(
            lease,
            json.dumps(report, ensure_ascii=False, sort_keys=True).encode(),
            "fusion_report",
            "application/json",
            parent_id=art.id,
        )
        graphs = page_layouts(
            [
                (
                    pg.page_index,
                    float(pg.height_px),
                    [
                        LineIn(a.atom_id, a.text, _bbox(a.polygon) if a.polygon else None)
                        for a in pg.atoms
                        if a.is_text_unit
                    ],
                )
                for pg in rev.pages
                if pg.height_px
            ]
        )
        layout = self._put(
            lease,
            json.dumps([g.to_json() for g in graphs], ensure_ascii=False, sort_keys=True).encode(),
            "layout_graph",
            "application/json",
            parent_id=art.id,
        )
        counts: dict[str, int] = {}
        for pg in report:
            for d in pg["decisions"]:
                counts[d["status"]] = counts.get(d["status"], 0) + 1
        self._manifest(
            lease,
            [ContextRef("candidates", lease.job_id)],
            [(ContextRef("candidates", lease.job_id), json.dumps(cand_data).encode())],
        )
        with self.d.db.tenant_session(lease.scope) as s:
            plan_rev = self._plan(s, self._job(s, lease)).revision
        joins, read_gaps = _page_joins(plan_rev, inspect, render, recog, rev)
        return StageOutput(
            NodeStatus.SUCCEEDED,
            {
                "draft_ir_artifact_id": art.id,
                "draft_ir_sha256": art.sha256,
                "fusion_report_artifact_id": fusion.id,
                "layout_artifact_id": layout.id,
                "decisions": counts,
                "joins": [j.to_json() for j in joins],
                **(
                    {"body_votes": [v.model_dump(mode="json") for v in initial]}
                    if initial is not None
                    else {}
                ),
                "comparison": "ordered_lines_v1",
                "read_gaps": read_gaps,
                "tables": [t.to_json() for t in tables],
            },
        )

    def _form_controls(self, lease: Lease, render: dict[str, Any]) -> dict[int, list[dict[str, Any]]]:
        """CV42 sidecars come from the untrusted worker: only well-formed boxes inside the page survive."""
        out: dict[int, list[dict[str, Any]]] = {}
        for p in render["pages"]:
            if p.get("failed") or not p.get("form_controls_artifact_id"):
                continue
            data = json.loads(self._read_artifact(lease, p["form_controls_artifact_id"])[1])
            w, h = p["width_px"], p["height_px"]
            good = []
            for c in data.get("controls", []) if isinstance(data, dict) else []:
                box, label, fill = c.get("box"), c.get("label_box"), c.get("fill")
                if not _valid_box(box, w, h) or (label is not None and not _valid_box(label, w, h)):
                    continue
                if fill is not None and not (isinstance(fill, int | float) and 0.0 <= fill <= 1.0):
                    continue
                good.append({"box": box, "label_box": label, "fill": fill})
            if good:
                out[p["index"]] = good
        return out

    def _native_groups(
        self, lease: Lease, render: dict[str, Any], candidates: list[dict[str, Any]]
    ) -> dict[int, list[list[str]]]:
        groups: dict[int, list[list[str]]] = {}
        for page in render["pages"]:
            mine = [
                {"data": c}
                for c in candidates
                if c["page_index"] == page["index"] and c["engine_id"] == NATIVE_ENGINE
            ]
            if not mine or not page.get("ruled_tables_artifact_id"):
                continue
            _, blob = self._read_artifact(lease, page["ruled_tables_artifact_id"])
            grids = [TableGrid.from_json(t) for t in json.loads(blob)["tables"]]
            groups[page["index"]] = native_column_groups(mine, grids)
        return groups

    def _attach_tables(
        self, lease: Lease, rev: DocumentRevision, render: dict[str, Any]
    ) -> tuple[DocumentRevision, list[TableReport]]:
        grids: dict[int, list[TableGrid]] = {}
        ink: dict[int, list[tuple[float, float, float, float]]] = {}
        for p in render["pages"]:
            if p.get("failed") or not p.get("ruled_tables_artifact_id"):
                continue
            data = json.loads(self._read_artifact(lease, p["ruled_tables_artifact_id"])[1])
            try:
                grids[p["index"]] = [TableGrid.from_json(t) for t in data["tables"]]
            except (KeyError, TypeError, ValueError) as exc:
                raise StageFailure("INVALID_HANDOFF", f"ruled tables page {p['index']}: {exc}"[:200]) from exc
            if p.get("ink_regions_artifact_id") and not p.get("ink_regions_truncated"):
                boxes = json.loads(self._read_artifact(lease, p["ink_regions_artifact_id"])[1])["boxes"]
                ink[p["index"]] = [(float(b[0]), float(b[1]), float(b[2]), float(b[3])) for b in boxes]
        if not grids:
            return rev, []
        return attach_tables(rev, grids, {k: v for k, v in ink.items() if k in grids} if ink else None)

    def _draft(self, lease: Lease) -> tuple[DocumentRevision, dict[int, str]]:
        rec = self._prev(lease, "reconcile")
        art, blob = self._read_artifact(lease, rec["draft_ir_artifact_id"])
        ref = ContextRef("draft_ir", art.id, art.sha256, art.size_bytes)
        self._manifest(lease, [ref], [(ref, blob)])
        rev = DocumentRevision.model_validate(json.loads(blob))
        render = self._prev(lease, "render")
        arts = {p["index"]: p["artifact_id"] for p in render["pages"] if not p.get("failed")}
        return rev, arts

    def stage_ground(self, lease: Lease) -> StageOutput:
        self._authorize(lease, "ir.ground", f"{lease.job_id}:ground", {})
        rev, _ = self._draft(lease)
        stats = {"atoms": 0, "localized": 0, "unlocalized": 0, "clipped": 0}
        for page in rev.pages:
            for a in page.atoms:
                stats["atoms"] += 1
                if a.polygon is None:
                    stats["unlocalized"] += 1
                    continue
                stats["localized"] += 1
                if (
                    page.width_px
                    and page.height_px
                    and any(not (0 <= x <= page.width_px and 0 <= y <= page.height_px) for x, y in a.polygon)
                ):
                    stats["clipped"] += 1
        violations = admit_revision(rev)
        cov = {str(p.page_index): coverage(p.atoms) for p in rev.pages}
        return StageOutput(
            NodeStatus.SUCCEEDED, {"grounding": stats, "violations": violations, "coverage": cov}
        )

    def _split_input(self, lease: Lease) -> tuple[SplitPin, DocumentRevision, dict[int, str], dict[str, Any]]:
        try:
            pin = SplitPin.model_validate(lease.payload["options"]["split"])
            with self.d.db.tenant_session(lease.scope) as s:
                job = self._job(s, lease)
                plan = self._plan(s, job)
                if plan.reason_code != "split:" + pin.fingerprint() or pin.digests != pin.request.schemas():
                    raise StageFailure("INVALID_HANDOFF", "split policy or schema changed")
                document_id = job.document_id
            art, data = self._read_artifact(lease, pin.input_id)
            if art.job_id != lease.job_id or art.sha256 != pin.input_sha256:
                raise StageFailure("INVALID_HANDOFF", "split input mismatch")
            snapshot = json.loads(data)
            rev = DocumentRevision.model_validate(snapshot["document"])
            if rev.document_id != document_id or rev.revision != pin.request.revision:
                raise StageFailure("INVALID_HANDOFF", "split source mismatch")
            pin.request.check_pages(snapshot["document"]["pages"])
            return (
                pin,
                rev,
                {int(k): v for k, v in snapshot["page_artifacts"].items()},
                snapshot["verification"],
            )
        except (KeyError, ValueError, TypeError) as exc:
            raise StageFailure("INVALID_HANDOFF", "invalid split input") from exc

    @staticmethod
    def _split_result(pin: SplitPin, ext: dict[str, Any]) -> SplitResult:
        try:
            report = SplitResult.model_validate(ext["split"])
            report.validate_against(pin, ext["fields"])
            return report
        except (KeyError, TypeError, ValueError) as exc:
            raise StageFailure("INVALID_HANDOFF", "invalid segment evidence or ranges") from exc

    def _split_extract(self, lease: Lease) -> StageOutput:
        self._authorize(lease, "extract.fields", f"{lease.job_id}:segment:0", {})
        pin, rev, arts, _ = self._split_input(lease)
        fields: list[dict[str, Any]] = []
        reports = []
        for index, part in enumerate(pin.request.ranges):
            if index:
                self._authorize(lease, "extract.fields", f"{lease.job_id}:segment:{index}", {})
            label = part.template
            chunk_count = failures = 0
            values: list[dict[str, Any]] = []
            if label:
                subset = scope_pages(rev, part.start, part.end)
                local_arts = {k: v for k, v in arts.items() if part.start <= k < part.end}
                schema = {
                    "source": "template",
                    "name": label,
                    "version": None,
                    "digest": pin.digests[label],
                    "document": TEMPLATES[label],
                }
                values, summary = self._extract(
                    lease, subset, local_arts, {"schema": schema, "skills": {}}, draft_id=pin.input_id
                )
                assert summary is not None
                chunk_count = summary["chunks"]
                failures = len(summary["failed_chunks"])
                namespace_fields(values, index)
                fields.extend(values)
            reports.append(
                SegmentReport(
                    index=index,
                    start=part.start,
                    end=part.end,
                    template=label,
                    digest=pin.digests[label] if label else None,
                    fields=len(values),
                    chunks=chunk_count,
                    failures=failures,
                )
            )
        result = SplitResult(
            source_revision=rev.revision, source_revision_sha256=pin.request.revision_sha256, ranges=reports
        )
        out = {
            "split": result.model_dump(mode="json"),
            "fields": fields,
            "instruction_like_atoms": [],
            "denied_document_tools": self._deny_document_requests(
                lease,
                sorted(
                    {
                        t
                        for p in rev.pages
                        for a in p.atoms
                        if a.kind == "line"
                        for t in proposed_tools(a.text)
                    }
                ),
            ),
        }
        self._split_result(pin, out)
        return StageOutput(NodeStatus.SUCCEEDED, out)

    def _body_decision(self, lease: Lease, rev: DocumentRevision) -> body_route.Decision:
        try:
            first = self._prev(lease, "reconcile", record=False)["body_votes"]
            return body_route.decide(
                lease.payload["options"], rev, [body_route.Vote.model_validate(v) for v in first]
            )
        except (ValueError, KeyError, TypeError) as exc:
            raise StageFailure("INVALID_HANDOFF", "invalid first-read classification") from exc

    def stage_extract(self, lease: Lease) -> StageOutput:
        if lease.payload["options"].get("split"):
            return self._split_extract(lease)
        self._authorize(lease, "extract.fields", f"{lease.job_id}:extract", {})
        rev, arts = self._draft(lease)
        opts = lease.payload["options"]
        body = self._body_decision(lease, rev) if opts.get("body_rules") else None
        if body:
            opts = body_route.selected(opts, body)
        route = template_route.decide(rev) if opts.get("auto_template") else None
        if route:
            try:
                opts = template_route.selected_options(opts, route)
            except ValueError as exc:
                raise StageFailure("INVALID_HANDOFF", str(exc)) from exc
        fields, extraction = self._extract(lease, rev, arts, opts)
        risky = [
            a.atom_id for p in rev.pages for a in p.atoms if a.is_text_unit and is_instruction_like(a.text)
        ]
        tools = sorted(
            {t for p in rev.pages for a in p.atoms if a.is_text_unit for t in proposed_tools(a.text)}
        )
        denied = self._deny_document_requests(lease, tools)
        return StageOutput(
            NodeStatus.SUCCEEDED,
            {
                "fields": fields,
                "extraction": extraction,
                **({"body_route": body.model_dump(mode="json")} if body else {}),
                **({"template_route": route.model_dump(mode="json")} if route else {}),
                "instruction_like_atoms": risky,
                "denied_document_tools": denied,
            },
        )

    def _extract(
        self,
        lease: Lease,
        rev: DocumentRevision,
        arts: dict[int, str],
        opts: dict[str, Any],
        *,
        draft_id: str | None = None,
    ) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
        """Legacy FieldSpec extraction, or the schema engine when the job pinned a schema (FR-17)."""
        pin = opts.get("schema")
        if not pin:
            try:
                specs = parse_specs(opts.get("fields") or [])
            except ValueError as exc:
                raise StageFailure("INVALID_OPTIONS", str(exc)[:200]) from exc
            return [f.model_dump(mode="json") for f in extract_fields(rev, specs, arts)], None
        try:
            schema = compile_schema(pin["document"])
        except SchemaError as exc:
            raise StageFailure("INVALID_OPTIONS", f"pinned schema no longer compiles: {exc}"[:200]) from exc
        if schema.digest != pin["digest"]:
            raise StageFailure("INVALID_HANDOFF", "pinned schema digest mismatch")
        schema, memory, aliases = self._memory_priors(lease, schema, pin, opts)
        providers: list[ExtractionProvider] = []
        for name in opts.get("extractors") or ["rules"]:
            providers.append(
                RulesProvider() if name == "rules" else self.d.extractors.get(name) or Unavailable(name)
            )
        draft_id = draft_id or self._prev(lease, "reconcile")["draft_ir_artifact_id"]
        sel, skill = self._select_skill(lease, rev, pin, opts)

        def put_context(blob: bytes) -> str:
            return self._put(
                lease, blob, "extraction_context", "text/plain; charset=utf-8", parent_id=draft_id
            ).id

        env = ProposeEnv(lease.scope, put_context, skill.instructions if skill else None)
        ledger = self._ledger()
        provider_calls = [0]
        assemblies: list[dict[str, Any]] = []

        def call(p: ExtractionProvider, ch: Chunk, focus: tuple[str, ...]) -> Reply:
            target = f"extract:{p.provider_id}:{ch.digest}:{','.join(focus)}"
            key = work_key(lease.scope, lease.job_id, lease.node_id, target, schema.digest)
            if p.remote:
                # An unchanged chunk can occur in both drafts. Never resend an uncertain delivery.
                if lease.stage == "repair":
                    original = work_key(lease.scope, lease.job_id, "extract", target, schema.digest)
                    with self.d.db.tenant_session(lease.scope) as s:
                        pending = s.scalar(
                            select(Invocation.id)
                            .where(
                                Invocation.job_id == lease.job_id,
                                Invocation.work_key == original,
                                Invocation.state.in_(("sent", "intent", "unknown_delivery", "blocked")),
                            )
                            .limit(1)
                        )
                    if pending:
                        return Reply(None, "UNKNOWN_DELIVERY")
                tool = EGRESS_TOOLS.get(p.provider_id)
                if tool is None:
                    return Reply(None, "EGRESS_TOOL_UNMAPPED")
                if tool not in sel.tools:
                    return Reply(None, "TOOL_DENIED:NOT_IN_SKILL")
                if skill is not None and provider_calls[0] >= skill.budget.max_provider_calls:
                    return Reply(None, "SKILL_BUDGET_EXHAUSTED")
                provider_calls[0] += 1
                try:
                    self._authorize(lease, tool, f"{lease.job_id}:{key}", {})
                except ToolDenied as exc:
                    return Reply(None, f"TOOL_DENIED:{exc.reason}")
            asm = None
            if p.remote:
                try:
                    asm = _assemble_chunk(target, p, ch, schema, focus, rev.revision, self.d.profile)
                except ContextViolation as exc:
                    assemblies.append({"target": target, "outcome": "refused", "code": exc.code})
                    return Reply(None, exc.code)
                assemblies.append(asm.to_json())
                if asm.outcome != "ok":
                    return Reply(None, "CONTEXT_SHARD_REQUIRED")
            inv = ledger.begin(
                lease,
                key=key,
                request_fp=request_fingerprint(
                    "extract.fields",
                    p.provider_id,
                    p.version,
                    {
                        "schema": schema.digest,
                        "focus": list(focus),
                        "inputs": [u.atom_id for _, u, _ in ch.entries()],
                    },
                ),
                tool="extract.fields",
                provider=p.provider_id,
                delivery="remote" if p.remote else "local",
            )
            if inv.blocked:
                return Reply(None, inv.blocked)
            if inv.reuse_artifact_id:
                return Reply(self._read_artifact(lease, inv.reuse_artifact_id)[1])
            call_env = env
            if asm is not None and getattr(p, "exact_wire_receipt", False):
                materialized_ids = [e.item_id for e in asm.materialized]

                def observe_request(body: bytes) -> None:
                    if ledger.fenced(lease):
                        raise LateResult(lease.item_id)
                    ledger.sent(lease, inv.invocation_id, hashlib.sha256(body).hexdigest(), materialized_ids)

                call_env = replace(env, observe_request=observe_request)
            elif asm is not None:
                ledger.sent(lease, inv.invocation_id, asm.wire_digest, [e.item_id for e in asm.materialized])
            else:
                ledger.sent(lease, inv.invocation_id, ch.digest, [u.atom_id for _, u, _ in ch.entries()])
            t0 = time.monotonic()
            reply = p.propose(ch, schema, call_env, focus)
            elapsed = int((time.monotonic() - t0) * 1000)
            refs: tuple[str, ...] = ()
            if reply.error == "UNKNOWN_DELIVERY":
                ledger.unknown(lease, inv.invocation_id, reply.error, 1)
            elif reply.error or reply.raw is None:
                ledger.failed(lease, inv.invocation_id, reply.error or "NO_REPLY", 1 if p.remote else 0)
            else:
                art = self._put(lease, reply.raw, "extraction_reply", "application/json", parent_id=draft_id)
                ledger.succeeded(lease, inv.invocation_id, art.id, 1 if p.remote else 0)
                refs = (art.id,)
            if p.remote:
                tool = EGRESS_TOOLS[p.provider_id]
                self._tool_result(
                    lease,
                    f"{lease.job_id}:{target}",
                    ToolResult(
                        "failed" if reply.error or reply.raw is None else "ok",
                        invocation_id=inv.invocation_id,
                        artifact_refs=refs,
                        reason_code=_reason_code(reply.error)
                        or (None if reply.raw is not None else "NO_REPLY"),
                        retryable=(reply.error or "").startswith("TRANSPORT_ERROR"),
                        billable_units=TOOL_COST.get(tool, 0),
                        elapsed_ms=elapsed,
                        truncated=reply.error == "TRUNCATED",
                    ),
                )
            return reply

        try:
            result = ExtractionEngine(schema, providers).run(rev, arts, env, call)
        except ValueError as exc:
            raise StageFailure("EXTRACTION_TOO_LARGE", str(exc)[:200]) from exc
        for f in result.fields:
            hit = aliases.get(str((f.get("provenance") or {}).get("label")))
            if hit:
                f["reasons"] = sorted(set(f["reasons"]) | {f"MEMORY_PRIOR:{hit}"})
                if f["disposition"] == "accepted":
                    f["disposition"] = "needs_review"
        log = result.log
        summary = {
            "schema_pin": {k: pin.get(k) for k in ("source", "id", "name", "version", "digest")},
            "providers": [p.provider_id for p in providers],
            "arrays": result.arrays,
            "chunks": log.chunks,
            "calls": log.calls,
            "failed_chunks": log.failed_chunks,
            "rejected": log.rejected[:200],
            "warnings": sorted(set(log.warnings))[:50],
            "reasks": log.reasks,
            **({"contract_coverage": log.contract_coverage} if log.contract_coverage else {}),
            "usage": log.usage,
            "context_assembly": assemblies[:200],
            "skill": sel.to_json() | {"locale": skill.locale if skill else None},
            "memory": memory,
        }
        return result.fields, summary

    def _memory_priors(
        self, lease: Lease, schema: CompiledSchema, pin: dict[str, Any], opts: dict[str, Any]
    ) -> tuple[CompiledSchema, dict[str, Any], dict[str, str]]:
        """FR-29.3: approved aliases published before this job was admitted, re-checked now for
        revocation, expiry, deletion and source availability; anything else falls back to the schema."""
        if opts.get("memory") == "off":
            return schema, {"mode": "off"}, {}
        facts = {"schema": str(pin.get("name") or f"inline:{schema.digest[:16]}")}
        with self.d.db.tenant_session(lease.scope) as s:
            job = self._job(s, lease)
            rc = recall(
                s,
                lease.scope.tenant_id,
                lease.scope.workspace_id,
                ("field_alias",),
                facts,
                as_of=job.created_at,
            )
        pri = apply_aliases(schema, rc.entries)
        used = sorted({eid for eid, _ in pri.applied.values()})
        if used:
            self._manifest(lease, [], [], memory=tuple(used))
        summary = {"mode": "on", "facts": facts} | rc.to_json()
        summary["applied"] = [
            {"id": eid, "field": p, "alias": a} for a, (eid, p) in sorted(pri.applied.items())
        ]
        summary["refused"] = [{"id": i, "reason": why} for i, why in pri.refused]
        return pri.schema, summary, {a: eid for a, (eid, _) in pri.applied.items()}

    def _governance_check(self, lease: Lease, extraction: dict[str, Any] | None) -> None:
        """Revocation and deletion beat pins at publication too (FR-29.4, FR-30.3)."""
        if not extraction:
            return
        key = (extraction.get("skill") or {}).get("skill")
        used = [e["id"] for e in (extraction.get("memory") or {}).get("applied", [])]
        with self.d.db.tenant_session(lease.scope) as s:
            if key and key in revoked_keys(s, lease.scope.tenant_id):
                raise StageFailure("PUBLISH_BLOCKED", f"SKILL_REVOKED:{key}")
            if used:
                bad = s.execute(
                    select(MemoryEntryRow.id).where(
                        MemoryEntryRow.tenant_id == lease.scope.tenant_id,
                        MemoryEntryRow.id.in_(used),
                        (MemoryEntryRow.revoked_at.is_not(None)) | (MemoryEntryRow.deleted_at.is_not(None)),
                    )
                ).first()
                if bad is not None:
                    raise StageFailure("PUBLISH_BLOCKED", f"MEMORY_REVOKED:{bad[0]}")

    def _select_skill(
        self, lease: Lease, rev: DocumentRevision, pin: dict[str, Any], opts: dict[str, Any]
    ) -> tuple[Selection, LoadedSkill | None]:
        """FR-30.2: metadata-only selection, then the pinned body for the job locale; any failure falls
        back to the base policy (plan tools, no guidance) with the reason recorded."""
        with self.d.db.tenant_session(lease.scope) as s:
            node_tools = frozenset(self._plan(s, self._job(s, lease)).node("extract").tools)
        facts: dict[str, str | bool] = {
            "schema_template": str(pin.get("name") or "") if pin.get("source") == "template" else "",
            "has_continued_tables": any(len(t.segments) > 1 for t in index_tables(rev).tables),
        }
        pins = opts.get("skills")
        sel = self.d.skills.select(facts, node_tools, pins=pins if isinstance(pins, dict) else None)
        if sel.skill is None:
            return sel, None
        with self.d.db.tenant_session(lease.scope) as s:
            revoked = revoked_keys(s, lease.scope.tenant_id)
        if sel.skill.manifest.key in revoked:
            return Selection(
                None, node_tools, [*sel.reasons, f"SKILL_REVOKED:{sel.skill.manifest.key}"]
            ), None
        try:
            loaded = self.d.skills.load(sel, str(opts.get("locale") or "zh-CN"), SKILL_CONTEXT_BYTES)
        except SkillError as exc:
            return Selection(None, node_tools, [*sel.reasons, f"{exc.code}:{sel.skill.manifest.key}"]), None
        ref = ContextRef("skill", loaded.key, loaded.digest.removeprefix("sha256:"), len(loaded.instructions))
        self._manifest(lease, [], [], skills=((ref, loaded),))
        return sel, loaded

    @staticmethod
    def _field_reviews(
        rev: DocumentRevision,
        fields: list[dict[str, Any]],
        vctx: VerificationContext,
        suspect_lines: set[str],
    ) -> list[dict[str, Any]]:
        reviews: list[dict[str, Any]] = []
        flagged_atoms = suspect_amount_atoms(rev, suspect_lines)
        contract: tuple[CompiledSchema, GroundingContext] | None = None

        def contract_context() -> tuple[CompiledSchema, GroundingContext]:
            nonlocal contract
            if contract is None:
                # Validation uses the contract vocabulary even if the live
                # catalog has since reassigned this template name.
                schema = compile_schema(CONTRACT)
                contract = (
                    schema,
                    GroundingContext.build(
                        rev, {p: a.artifact_id for p, a in vctx.page_artifacts.items()}, schema
                    ),
                )
            return contract

        for f in fields:
            fv = FieldValue.model_validate(f)
            reasons = list(fv.reasons)
            if fv.type == "number":
                reasons.extend(
                    flagged_atoms[key]
                    for ev in fv.evidence
                    if (key := (ev.page_index, ev.atom_id)) in flagged_atoms
                )
            for ev in fv.evidence:
                res = verify_evidence(ev, vctx)
                if not res.ok:
                    reasons.append(f"FIELD_UNGROUNDED:{res.reason}")
                elif res.text != fv.raw:
                    reasons.append("FIELD_EVIDENCE_TEXT_MISMATCH")
            if fv.name.rsplit(".", 1)[-1] == "sign_date" and fv.type == "date":
                day = compact_signing_day(fv.raw or "")
                origin = f.get("provenance") or {}
                if COMPACT_DAY in fv.reasons or (day and fv.normalized):
                    date_schema, date_context = contract_context()
                    if not (
                        day
                        and day == fv.normalized
                        and COMPACT_DAY in fv.reasons
                        and len(fv.evidence) == 1
                        and fv.disposition == "needs_review"
                        and origin.get("kind") == "literal"
                        and origin.get("normalizer") == "compact_signing_day_v1"
                        and origin.get("input") == fv.raw
                        and origin.get("precision") == "day"
                        and SIGNING_LABEL.fullmatch(origin.get("label") or "")
                        and intact_signing(
                            date_context,
                            fv.evidence[0],
                            date_schema.by_path()["sign_date"],
                            origin["label"],
                            set(fv.reasons),
                        )
                        and not any(
                            r.startswith("FIELD_UNGROUNDED:") or r == "FIELD_EVIDENCE_TEXT_MISMATCH"
                            for r in reasons
                        )
                    ):
                        raise StageFailure("INVALID_HANDOFF", "invalid compact signing date")
            if WORDS_ONLY in fv.reasons and not (
                fv.raw
                and len(fv.evidence) == 1
                and fv.type == "number"
                and f.get("unit") == "CNY"
                and fv.name.rsplit(".", 1)[-1] == "amount"
                and fv.disposition == "needs_review"
            ):
                raise StageFailure("INVALID_HANDOFF", "invalid standalone amount")
            if words := f.get("cny_check"):
                citation = EvidenceRef.model_validate(words["citation"])
                resolution = verify_evidence(citation, vctx)
                if marker := words.get("tax_marker"):
                    tax_ref = EvidenceRef.model_validate(marker["citation"])
                    tax_resolution = verify_evidence(tax_ref, vctx)
                    if (
                        not tax_resolution.ok
                        or tax_resolution.text != marker["raw"]
                        or tax_ref.page_index != citation.page_index
                        or not tax_ref.text_span
                        or not fv.evidence
                        or not fv.evidence[0].text_span
                        or tax_ref.text_span[0] < fv.evidence[0].text_span[1]
                        or fv.name.rsplit(".", 1)[-1] != "amount"
                        or fv.type != "number"
                        or f.get("unit") != "CNY"
                        or fv.disposition != "needs_review"
                    ):
                        raise StageFailure("INVALID_HANDOFF", "invalid detached tax label")
                written_literal = words["raw"]
                if continuation := words.get("continuation"):
                    trailing = EvidenceRef.model_validate(continuation["citation"])
                    verified = verify_evidence(trailing, vctx)
                    if (
                        words.get("version") != 2
                        or not verified.ok
                        or verified.text != continuation["raw"]
                        or citation.page_index != trailing.page_index
                        or not citation.text_span
                        or not trailing.text_span
                        or citation.text_span[1] > trailing.text_span[0]
                        or not fv.evidence
                        or not fv.evidence[0].text_span
                        # A figures-first fee must survive reconstruction below,
                        # including when a split range namespaces its field.
                        or not (
                            trailing.text_span[1] <= fv.evidence[0].text_span[0]
                            or (
                                fv.name.rsplit(".", 1)[-1] == "amount"
                                and (f.get("provenance") or {}).get("label") == AGREEMENT_FEE
                                and f.get("item") is None
                                and fv.raw
                                and fv.critical
                                and fv.disposition == "needs_review"
                                and fv.evidence[0].text_span[1] <= citation.text_span[0]
                            )
                        )
                        or fv.name.rsplit(".", 1)[-1] != "amount"
                        or fv.type != "number"
                        or f.get("unit") != "CNY"
                    ):
                        raise StageFailure("INVALID_HANDOFF", "invalid written continuation")
                    written_literal += continuation["raw"]
                if VARIANT_WORDS in fv.reasons:
                    variant = variant_spelling(written_literal)
                    if not continuation or not variant or fv.disposition != "needs_review" or not fv.critical:
                        raise StageFailure("INVALID_HANDOFF", "invalid mixed written amount")
                    written_literal = variant
                if "ending_raw" in words and "ending_citation" not in words:
                    raise StageFailure("INVALID_HANDOFF", "missing written amount continuation")
                if "ending_citation" in words:
                    if continuation:
                        raise StageFailure("INVALID_HANDOFF", "duplicate written amount continuation")
                    end_ref = EvidenceRef.model_validate(words["ending_citation"])
                    end_reading = verify_evidence(end_ref, vctx)
                    if "ending_raw" in words:
                        if (
                            not end_reading.ok
                            or end_reading.text != words["ending_raw"]
                            or fv.name != "amount"
                            or f.get("unit") != "CNY"
                            or not fv.evidence
                            or not valid_continuation(rev, fv.evidence[0], citation, end_ref)
                        ):
                            raise StageFailure("INVALID_HANDOFF", "invalid written amount continuation")
                    elif (
                        not end_reading.ok
                        or end_reading.text != "整"
                        or not words["raw"].endswith("元")
                        or end_ref.page_index != citation.page_index
                        or not end_ref.text_span
                        or not citation.text_span
                        or not fv.evidence
                        or not fv.evidence[0].text_span
                        or not 0 <= end_ref.text_span[0] - citation.text_span[1] <= 4
                        or rev.text[citation.text_span[1] : end_ref.text_span[0]].strip()
                        or rev.text[end_ref.text_span[1] : fv.evidence[0].text_span[0]] != "（"
                    ):
                        raise StageFailure("INVALID_HANDOFF", "invalid written amount ending")
                    written_literal += end_reading.text or ""
                if (
                    not resolution.ok
                    or resolution.text != words["raw"]
                    or not fv.evidence
                    or citation.page_index != fv.evidence[0].page_index
                    or financial_amount(written_literal) != words["computed"]
                    or words["status"] != "match"
                    and fv.normalized is not None
                ):
                    raise StageFailure("INVALID_HANDOFF", "invalid written amount evidence")
            # Reconstruct the clause even when an intermediate handoff
            # omitted its entire check. A verified digit span alone cannot
            # establish that the amount belongs to this contract.
            if (
                fv.evidence
                and fv.raw
                and f.get("unit") == "CNY"
                and fv.type == "number"
                and fv.name.rsplit(".", 1)[-1] == "amount"
            ) or (words and words.get("header")):
                price_schema, price_context = contract_context()
                parsed_price = normalize_extracted(fv.raw or "", price_schema.by_path()["amount"])
                expected_number = None if AMOUNT_ALERTS.intersection(fv.reasons) else parsed_price.value
                capitals = capital_evidence(price_context, f["evidence"][0]) if fv.evidence else None
                if capitals or WORDS_ONLY in fv.reasons:
                    if (
                        not capitals
                        or WORDS_ONLY not in fv.reasons
                        or "CRITICAL_FIELD_REQUIRES_REVIEW" not in fv.reasons
                        or words
                        or not fv.critical
                        or financial_amount(fv.raw or "") != capitals[1]
                        or (f.get("provenance") or {}).get("input") != fv.raw
                        or (f.get("provenance") or {}).get("normalizer") != "cny_capitals_v1"
                        or (f.get("provenance") or {}).get("label") != capitals[0]
                        or any(
                            r.startswith("FIELD_UNGROUNDED:") or r == "FIELD_EVIDENCE_TEXT_MISMATCH"
                            for r in reasons
                        )
                    ):
                        raise StageFailure("INVALID_HANDOFF", "invalid standalone amount evidence")
                    expected_number = None if AMOUNT_ALERTS.intersection(fv.reasons) else capitals[1]
                    if fv.normalized != expected_number:
                        raise StageFailure("INVALID_HANDOFF", "invalid standalone amount value")
                probe = {
                    "name": "amount",
                    "type": "number",
                    "unit": "CNY",
                    "evidence": f["evidence"],
                    "normalized": expected_number,
                    "reasons": [],
                }
                check_amounts(price_context, [probe])
                expected = probe.get("cny_check")
                header = (words or {}).get("header") or (expected or {}).get("header")
                # Preserve every printed contradiction, even if the handoff
                # removed both the reason and the accompanying comparison.
                required = set(probe["reasons"]) | ({"AMOUNT_FRAGMENTED_DIGITS"} & set(parsed_price.reasons))
                detached = (words or {}).get("tax_marker") or (expected or {}).get("tax_marker")
                wrapped = (words or {}).get("continuation") or (expected or {}).get("continuation")
                if (header or detached or wrapped or fv.name == "amount" and f.get("item") is None) and (
                    expected != words
                    or not fv.evidence
                    or not intact_price(price_context, f["evidence"][0])
                    or not required.issubset(fv.reasons)
                    or header
                    and not verify_evidence(EvidenceRef.model_validate(header["citation"]), vctx).ok
                    or fv.normalized is not None
                    and fv.normalized != probe["normalized"]
                ):
                    raise StageFailure("INVALID_HANDOFF", "invalid price clause evidence")
            for alt in f.get("alternatives", []):
                if alt.get("citation"):
                    check = verify_evidence(EvidenceRef.model_validate(alt["citation"]), vctx)
                    if not check.ok or check.text != alt.get("raw"):
                        reasons.append("ALTERNATIVE_UNGROUNDED")
            if reasons:
                reviews.append(
                    {
                        "target": f"field:{fv.name}",
                        "atom_id": fv.evidence[0].atom_id if fv.evidence else None,
                        "reasons": sorted(set(reasons)),
                    }
                )
        return reviews

    def stage_verify(self, lease: Lease) -> StageOutput:
        self._authorize(lease, "ir.verify", f"{lease.job_id}:verify", {})
        if lease.payload["options"].get("split"):
            pin, rev, arts, checks = self._split_input(lease)
            ext = self._prev(lease, "extract")
            self._handoff_manifest(lease, [("fields", "extract", ext)])
            self._split_result(pin, ext)
            ctx = VerificationContext(
                caller_tenant_id=lease.scope.tenant_id,
                revision_tenant_id=lease.scope.tenant_id,
                revision=rev,
                page_artifacts={
                    p.page_index: PageArtifact(arts[p.page_index], p.render_sha256)
                    for p in rev.pages
                    if p.page_index in arts
                },
                transforms={},
            )
            checks["reviews"].extend(self._field_reviews(rev, ext["fields"], ctx, set()))
            checks.update(auto_accept=False, auto_accept_reason="split_requires_review")
            return StageOutput(NodeStatus.SUCCEEDED, checks)
        rev, _ = self._draft(lease)
        ext = self._prev(lease, "extract")
        violations = self._prev(lease, "ground").get("violations", [])
        self._handoff_manifest(lease, [("fields", "extract", ext)])
        out = self._verify_revision(lease, rev, ext["fields"], ext["instruction_like_atoms"], violations)
        return StageOutput(NodeStatus.SUCCEEDED, out)

    def _verify_revision(
        self,
        lease: Lease,
        rev: DocumentRevision,
        fields: list[dict[str, Any]],
        instruction_like: list[str],
        violations: list[str],
        recog: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        recog = recog if recog is not None else self._prev(lease, "recognize")
        render = self._prev(lease, "render")
        problems = validate_structure(rev)
        if problems:
            raise StageFailure("IR_INVALID", "; ".join(problems[:5]))
        reviews: list[dict[str, Any]] = []
        vctx = VerificationContext(
            caller_tenant_id=lease.scope.tenant_id,
            revision_tenant_id=lease.scope.tenant_id,
            revision=rev,
            page_artifacts={
                p["index"]: PageArtifact(p["artifact_id"], p.get("sha256"))
                for p in render["pages"]
                if not p.get("failed")
            },
            transforms={},
        )
        joins = self._prev(lease, "reconcile")["joins"]
        conflicts = {
            finding["target"]
            for report in joins
            if report["join_kind"] == "independent_evidence"
            for finding in report["uncertain"]
            if finding["reason"] == "conflict"
        }
        if conflicts:
            reviews.extend(_conflict_reviews(rev, conflicts))
        for v in violations:
            atom_id, _, reason = v.partition(":")
            reviews.append(
                {"target": f"atom:{atom_id}", "atom_id": atom_id, "reasons": [f"GROUNDING:{reason}"]}
            )
        suspect_lines = {
            cid
            for engines in recog["engines"].values()
            for cid in engines.get("E09", {}).get("amount_digit_alerts", [])
        }
        reviews.extend(self._field_reviews(rev, fields, vctx, suspect_lines))
        rules = parse_rules(lease.payload["options"].get("rules") or [])
        if rules:
            values = {f["name"]: f.get("raw") for f in fields}
            for viol in validate(values, rules):
                reviews.append(
                    {
                        "target": f"field:{viol.field}",
                        "atom_id": None,
                        "reasons": [f"RULE_VIOLATION:{viol.rule_id}:{viol.code}"],
                    }
                )
        coverage_reports: dict[str, Any] = {}
        candidates_by_id = {c.candidate_id: c for c in rev.candidates}
        recog_engines = self._prev(lease, "recognize")["engines"]
        for p in render["pages"]:
            if p.get("failed") or not p.get("ink_regions_artifact_id"):
                continue
            native_boxes = None
            if recog_engines.get(str(p["index"]), {}).get(NATIVE_ENGINE, {}).get("status") == "ok":
                layer = json.loads(self._read_artifact(lease, p["text_layer_artifact_id"])[1])
                native_boxes = [_bbox(ln["polygon"]) for ln in layer["lines"]]
            ink = json.loads(self._read_artifact(lease, p["ink_regions_artifact_id"])[1])
            # The render worker has already mapped detector boxes back to original-render pixels.
            ink_boxes = [(float(b[0]), float(b[1]), float(b[2]), float(b[3])) for b in ink["boxes"]]
            page_ir = next((pg for pg in rev.pages if pg.page_index == p["index"]), None)
            page_atoms = page_ir.atoms if page_ir else []
            frames = [_bbox(a.polygon) for a in page_atoms if a.kind == "table" and a.polygon]
            ink_boxes = [b for b in ink_boxes if not any(_iou(b, f) >= TABLE_FRAME_IOU for f in frames)]
            lines = [
                _bbox(a.polygon)
                for a in (page_ir.atoms if page_ir else [])
                if a.kind in ("line", "word") and a.polygon
            ]
            if native_boxes:
                lines.extend(
                    box
                    for atom in page_atoms
                    if (box := _verified_digit_box(atom, candidates_by_id)) is not None
                )
            rep = coverage_report(
                lines,
                {"cv_ink_words": ink_boxes, "native_text": native_boxes},
                min_side_px=COVERAGE_MIN_SIDE_PX * (p.get("dpi") or 150) / 150,
                truncated=bool(p.get("ink_regions_truncated")),
            )
            coverage_reports[str(p["index"])] = rep.to_json() | {"truncated": p.get("ink_regions_truncated")}
            coverage_reasons = [f"COVERAGE_GAP:{len(rep.gap_regions)}"] if rep.gap_regions else []
            if p.get("ink_regions_truncated"):
                coverage_reasons.append("COVERAGE_CHECK_TRUNCATED")
            if coverage_reasons:
                reviews.append(
                    {
                        "target": f"page:{p['index']}",
                        "atom_id": None,
                        "reasons": coverage_reasons,
                    }
                )
        for atom_id in instruction_like:
            reviews.append(
                {"target": f"atom:{atom_id}", "atom_id": atom_id, "reasons": ["INSTRUCTION_LIKE_TEXT"]}
            )
        for p in render["pages"]:
            if p.get("failed"):
                reviews.append(
                    {
                        "target": f"page:{p['index']}",
                        "atom_id": None,
                        "reasons": [f"PAGE_FAILED:{p['reason']}"],
                    }
                )
        for pidx, engines in recog["engines"].items():
            for eid, e in engines.items():
                if e["status"] != "ok":
                    reviews.append(
                        {
                            "target": f"page:{pidx}",
                            "atom_id": None,
                            "reasons": [f"ENGINE_FAILED:{eid}:{e.get('error')}"],
                        }
                    )
        for page in rev.pages:
            for a in page.atoms:
                if a.kind == "line" and a.localization == "unavailable":
                    reviews.append(
                        {"target": f"atom:{a.atom_id}", "atom_id": a.atom_id, "reasons": ["MISSING_GEOMETRY"]}
                    )
        missing_scores = sum(1 for c in rev.candidates if c.granularity == "line" and not c.native_scores)
        opts = lease.payload["options"]
        routes = recog.get("routes", {})
        languages = {
            r["analysis"]["language"] for r in routes.values() if (r.get("analysis") or {}).get("language")
        }
        bucket_language = opts["languages"]
        if languages and (opts.get("script_policy") or opts.get("page_languages")):
            policy = opts.get("script_policy", "fixed") + ("+manual" if opts.get("page_languages") else "")
            bucket_language = policy + "@" + ",".join(sorted(languages))
        if opts.get("deskew_policy"):
            bucket_language = DESKEW_METHOD + "@" + bucket_language
        gate = acceptance_gate(
            self.d.calibration,
            Bucket(
                engine_version=",".join(sorted({e for pg in recog["engines"].values() for e in pg})),
                route="|".join(sorted({r["route_reason"] for r in routes.values()})),
                language=bucket_language,
                scenario=opts.get("mode", "balanced"),
            ),
        )
        if opts.get("scan_recovery_policy"):
            gate.allowed, gate.reasons = False, ["experimental_scan_recovery", *gate.reasons]
        if not BUDGETS[opts.get("mode", "balanced")].auto_accept_allowed:
            gate.allowed, gate.reasons = False, [f"mode_forbids_auto_accept:{opts['mode']}", *gate.reasons]
        insp = self._prev(lease, "inspect")
        features = JobFeatures(
            source=source_of(insp["media_type"], insp["has_text_layer"]),
            layouts=frozenset(r["family"] for r in routes.values()) or frozenset({"none"}),
            language=bucket_language,
            model_lineages=frozenset(
                f"{e['lineage']}@{e.get('engine_version')}"
                for pg in recog["engines"].values()
                for e in pg.values()
                if e.get("lineage")
            ),
            policy_version=POLICY_VERSION,
        )
        window = self._drift_window(lease) if self.d.drift_baseline is not None else None
        safe = safe_defaults(self.d.drift_baseline, features, window)
        if not safe.auto_accept_allowed:
            gate.allowed, gate.reasons = False, [*gate.reasons, *(f"drift:{r}" for r in safe.reasons)]
        return {
            "reviews": reviews,
            "candidates_without_native_score": missing_scores,
            "coverage": coverage_reports,
            "auto_accept": False,
            "auto_accept_reason": ";".join(gate.reasons) or "gate_passed_but_disabled_in_this_phase",
            "drift": {
                "features": {
                    "source": features.source,
                    "layouts": sorted(features.layouts),
                    "language": features.language,
                    "model_lineages": sorted(features.model_lineages),
                    "policy_version": features.policy_version,
                },
                **safe.to_json(),
                "window": None
                if window is None
                else {"jobs": window.jobs, "status": window.status, "distances": window.distances},
            },
        }

    def _drift_window(self, lease: Lease) -> WindowReport:
        """Recent finished jobs of this tenant, newest first, excluding the current one."""
        assert self.d.drift_baseline is not None
        with self.d.db.tenant_session(lease.scope) as s:
            rows = (
                s.execute(
                    select(WorkItem.result)
                    .where(
                        WorkItem.tenant_id == lease.scope.tenant_id,
                        WorkItem.node_id == "verify",
                        WorkItem.job_id != lease.job_id,
                        WorkItem.status.in_([NodeStatus.SUCCEEDED.value, NodeStatus.PARTIAL.value]),
                    )
                    .order_by(WorkItem.updated_at.desc())
                    .limit(DRIFT_WINDOW_JOBS)
                )
                .scalars()
                .all()
            )
        window = [features_from_json(f) for r in rows if r and (f := (r.get("drift") or {}).get("features"))]
        return window_drift(self.d.drift_baseline, window)

    # ------------------------------------------------------------------ repair (FR-15)

    def _retry_usage(
        self, lease: Lease, pages: dict[int, dict[str, Any]]
    ) -> tuple[dict[int, int], set[tuple[int, str]]]:
        """Failed optional nodes have no output port. Account for their effects from the durable ledger."""
        counts: dict[int, int] = {}
        uncertain: set[tuple[int, str]] = set()
        with self.d.db.tenant_session(lease.scope) as s:
            plan = self._plan(s, self._job(s, lease))
            targets = {
                work_key(
                    lease.scope,
                    lease.job_id,
                    d.node_id,
                    f"page:{t.page_index}:{t.engine}",
                    page["deskew"]["ocr_sha256"] if self._ocr_variant(page) else page["sha256"],
                ): (t.page_index, t.engine)
                for d in plan.deltas
                for t in d.retry_targets
                if (page := pages.get(t.page_index)) is not None
            }
            if targets:
                counted: set[str] = set()
                for inv in s.scalars(
                    select(Invocation).where(
                        Invocation.job_id == lease.job_id,
                        Invocation.node_id.like("recognize#%"),
                        Invocation.tool == "ocr.recognize",
                    )
                ):
                    pair = targets.get(inv.work_key)
                    if pair is None:
                        raise StageFailure("INVALID_HANDOFF", "unbound retry invocation")
                    pending = inv.delivery == "remote" and inv.state in {
                        "unknown_delivery",
                        "intent",
                        "sent",
                        "blocked",
                    }
                    if pending:
                        uncertain.add(pair)
                    if (inv.wire_digest or pending) and inv.work_key not in counted:
                        counted.add(inv.work_key)
                        counts[pair[0]] = counts.get(pair[0], 0) + 1
        return counts, uncertain

    def stage_repair(self, lease: Lease) -> StageOutput:
        self._authorize(lease, "repair.diagnose", f"{lease.job_id}:repair:diagnose", {})
        rev, arts = self._draft(lease)
        render = self._prev(lease, "render")
        recog = self._prev(lease, "recognize")
        ext = self._prev(lease, "extract")
        ver = self._prev(lease, "verify")
        self._handoff_manifest(lease, [("fields", "extract", ext), ("verification", "verify", ver)])
        opts = lease.payload["options"]
        if opts.get("body_rules"):
            decision = self._body_decision(lease, rev)
            if ext.get("body_route") != decision.model_dump(mode="json"):
                raise StageFailure("INVALID_HANDOFF", "body route changed")
            opts = body_route.selected(opts, decision)
        if opts.get("auto_template"):
            try:
                opts = template_route.selected_options(
                    opts, template_route.TemplateRoute.model_validate(ext.get("template_route"))
                )
            except ValueError as exc:
                raise StageFailure("INVALID_HANDOFF", "invalid automatic template selection") from exc
        mode = opts.get("mode", "balanced")
        schema = opts.get("schema") or {}
        diags = diagnose(
            rev,
            ver,
            recog,
            ext["fields"],
            cny_pages=frozenset(
                int(index)
                for index, route in recog["routes"].items()
                if opts["engines"] == ["E09"]
                and not getattr(self.d.providers.get("E09"), "remote", False)
                and "chi_sim" in ((route.get("analysis") or {}).get("language") or opts["languages"])
            ),
            purchase_template=opts["engines"] == ["E09"]
            and schema.get("source") == "template"
            and schema.get("name") == "purchase_contract"
            and opts.get("scan_recovery_policy") in LINE_METHODS,
            invoice_template=opts["engines"] == ["E09"]
            and schema.get("source") == "template"
            and schema.get("name") == "vat_invoice",
            pending_split=bool(ext.get("template_route") and not ext["template_route"]["label"]),
        )
        pages = {p["index"]: p for p in render["pages"] if not p.get("failed")}
        glm = self.d.providers.get("E02")
        from omniocr.engines.ppv5 import MobileCPU

        mobile = bool(
            opts.get("high_res_roi")
            and "E10" in opts["engines"]
            and local_cpu_engines(opts["engines"])
            and self.d.profile.name == "cpu"
            and isinstance(self.d.providers.get("E10"), MobileCPU)
        )
        glm_reader = "E10" if opts["engines"] == ["E10", "E02"] else "E09"
        glm_pair = set(opts["engines"]) == {glm_reader, "E02"}
        price_field = next((f for f in ext["fields"] if f["name"] == "amount"), None)
        check_spelling = bool(
            mobile
            and price_field
            and {"CNY_COST_SCOPE", VARIANT_WORDS, SERVICE_SCOPE, AGREEMENT_SCOPE}.intersection(
                price_field.get("reasons", [])
            )
        )
        if (
            (mobile or (isinstance(glm, ContractGLM) and glm.grant.price_bands and glm_pair))
            and schema.get("source") == "template"
            and schema.get("name") == "purchase_contract"
            and price_field
            and (
                check_spelling
                or (
                    price_field.get("normalized") is None
                    and (
                        price_field.get("disposition") in ("missing", "unsupported")
                        or "NUMBER_UNPARSEABLE" in price_field.get("reasons", [])
                    )
                    and not price_field.get("cny_check")
                    and (
                        not price_field.get("alternatives")
                        or {"NUMBER_UNPARSEABLE", "FIELD_CONFLICT"} <= set(price_field.get("reasons", []))
                    )
                )
            )
        ):
            eligible = {
                i
                for i, p in pages.items()
                if p.get("pdf_points")
                and (
                    p.get("dpi") == 200
                    if mobile
                    else isinstance(glm, ContractGLM)
                    and p.get("dpi") == glm.grant.dpi
                    and glm.permits_band(i, render["source_sha256"], p["sha256"])
                )
            }
            price_ids = {ev["atom_id"] for ev in price_field.get("evidence", [])}
            spelling_anchor = None
            if check_spelling:
                spelling_anchor = (price_field.get("cny_check") or {}).get("citation", {}).get("atom_id")
                if {SERVICE_SCOPE, AGREEMENT_SCOPE}.intersection(
                    price_field.get("reasons", [])
                ) and price_field.get("evidence"):
                    cited = price_field["evidence"][0]["atom_id"]
                    spelling_anchor = next(
                        (
                            a.parent_id if a.kind == "word" else a.atom_id
                            for page_ in rev.pages
                            for a in page_.atoms
                            if a.atom_id == cited
                        ),
                        None,
                    )
                if spelling_anchor:
                    price_ids = {spelling_anchor}
            if price_ids:
                # Restrict the search to the same review scope used for the located item.
                from omniocr.review.handoff import NEIGHBOUR_PAGES

                evidence_pages = {
                    p.page_index for p in rev.pages if any(a.atom_id in price_ids for a in p.atoms)
                }
                eligible &= {
                    i + delta
                    for i in evidence_pages
                    for delta in range(-NEIGHBOUR_PAGES, NEIGHBOUR_PAGES + 1)
                }
            regions = (
                mobile_regions(rev, eligible, price_ids, signing=False)
                if mobile
                else price_regions(rev, eligible, price_ids, reader=glm_reader)
            )
            if mobile:
                # A visible total heading is required. A generic occurrence of RMB
                # must not consume the per-page slot intended for a signing date.
                regions = [
                    d for d in regions if d.evidence.get("explicit_total") or d.atom_ids[0] in price_ids
                ]
            if spelling_anchor:
                # Preserve the high-resolution check for the newly readable declaration.
                # The next line can contain an unrelated price heading.
                regions = [d for d in regions if d.atom_ids[0] == spelling_anchor]
            if price_field.get("alternatives"):
                # Conflict diagnostics only. Never let a weak heading trigger a speculative read.
                regions = [d for d in regions if d.evidence.get("explicit_total")]
            diags.extend(regions)
        date_field = next((f for f in ext["fields"] if f["name"] == "sign_date"), None)
        if (
            (mobile or (isinstance(glm, ContractGLM) and glm.grant.date_bands and glm_pair))
            and schema.get("source") == "template"
            and schema.get("name") == "purchase_contract"
            and date_field
            and (
                date_field.get("normalized") is None
                or set(date_field.get("reasons", [])).intersection(
                    {
                        COMPACT_DAY,
                        "DATE_PRECISION_MONTH",
                        "DATE_MIXED_SEPARATORS",
                        "DATE_STENCIL_REVIEW",
                        "FIELD_CONFLICT",
                    }
                )
            )
        ):
            from omniocr.review.handoff import NEIGHBOUR_PAGES

            # One slot per pinned page, even when the operator has enabled both roles.
            used_price = {d.page_index for d in diags if d.kind == "price_band"}
            date_ids = {ev["atom_id"] for ev in date_field.get("evidence", [])}
            allowed = {
                p.page_index + delta
                for p in rev.pages
                if any(a.atom_id in date_ids for a in p.atoms)
                for delta in range(-NEIGHBOUR_PAGES, NEIGHBOUR_PAGES + 1)
            }
            date_pages = {
                i
                for i, p in pages.items()
                if i not in used_price
                and (not date_ids or i in allowed)
                and p.get("pdf_points")
                and (
                    p.get("dpi") == 200
                    if mobile
                    else isinstance(glm, ContractGLM)
                    and p.get("dpi") == glm.grant.dpi
                    and glm.permits_date_band(i, render["source_sha256"], p["sha256"])
                )
            }
            diags.extend(
                mobile_date_regions(rev, date_pages, date_ids, date_field)
                if mobile
                else date_regions(rev, date_pages, date_ids, reader=glm_reader)
            )
        numeric_rows = {
            a.atom_id: (_bbox(a.polygon), a.text)
            for p in rev.pages
            for a in p.atoms
            if a.kind == "line" and a.polygon and a.text and any(c.isdigit() for c in a.text)
        }
        ranked = rank(diags, {i: float(p["width_px"] * p["height_px"]) for i, p in pages.items()})
        if (
            mobile
            and "E09" in opts["engines"]
            and schema.get("source") == "template"
            and schema.get("name") == "purchase_contract"
        ):
            anchors = {
                e["atom_id"]
                for field in ext["fields"]
                if field["name"] in {"amount", "sign_date", "contract_no"}
                for e in field.get("evidence", [])
                if e.get("atom_id")
            }
            anchors.update(
                a.parent_id
                for pg in rev.pages
                for a in pg.atoms
                if a.kind == "word" and a.atom_id in anchors and a.parent_id
            )
            ranked = prioritize_gaps(ranked, anchors)
        lineage_of = {
            eid: v.get("lineage")
            for pg in recog["engines"].values()
            for eid, v in pg.items()
            if v.get("status") == "ok"
        }
        assert self.d.kill is not None and self.d.breakers is not None
        callable_engines = {
            e: lineage_of.get(e)
            for e in opts["engines"]
            if e in self.d.providers
            and self.d.kill.engaged("engine", e, lease.scope.tenant_id) is None
            and self.d.breakers.get(e).routable_state().value in ("configured", "ready", "degraded")
        }
        caps = Capabilities(
            callable_engines,
            frozenset(
                e
                for e in callable_engines
                if Capability.RECOGNIZE_REGIONS in self.d.providers[e].capabilities().operations
            ),
        )
        used = {lin for lin in lineage_of.values()}
        b = BUDGETS[mode]
        retry_counts, pending_retries = self._retry_usage(lease, pages)
        calls_used = {
            int(k): max(
                len(v) + retry_counts.get(int(k), 0), recog["routes"].get(k, {}).get("calls_after", 0)
            )
            for k, v in recog["engines"].items()
        }
        budget = RepairBudget(
            {i: max(0, b.calls_per_page - calls_used.get(i, 0)) for i in pages},
            rounds_per_roi=min(2, b.calls_per_roi),
        )
        snap = lease.payload.get("config_snapshot") or {}
        rev_sha = self._prev(lease, "reconcile")["draft_ir_sha256"]
        uncertain = {
            (int(pidx), eid)
            for pidx, pg in recog["engines"].items()
            for eid, v in pg.items()
            if str(v.get("error")).split(":", 1)[0] == "UNKNOWN_DELIVERY"
        } | pending_retries
        records: list[dict[str, Any]] = []
        new_cands: list[dict[str, Any]] = []
        accepted: list[dict[str, Any]] = []
        written_rereads: list[dict[str, Any]] = []
        written_sources = {a.atom_id: a for p in rev.pages for a in p.atoms if a.kind == "line"}
        name_rereads: list[dict[str, Any]] = []
        format_rereads: list[dict[str, Any]] = []
        date_bands: list[dict[str, Any]] = []
        price_bands: list[dict[str, Any]] = []
        name_sources = {a.atom_id: a.text for p in rev.pages for a in p.atoms if a.kind == "line"}
        amount_rereads: list[dict[str, Any]] = []
        row_replacements: set[tuple[str, str]] = set()
        reread: list[tuple[int, str, tuple[int, int, int, int], str | None]] = []
        resolved: set[str] = set()
        human: set[str] = set()
        drift = ver.get("drift") or {}
        withheld = (
            "repair_off"
            if opts.get("repair") == "off"
            else "drift_contracted"
            if drift.get("auto_repair_allowed") is False
            else None
        )
        # The persisted ledger already includes diagnosis. Do not dispatch a
        # partial ROI when its separate 400 DPI render cannot be authorized.
        with self.d.db.tenant_session(lease.scope) as s:
            repair_broker = Broker(self._plan(s, self._job(s, lease)))
        # Allowed tool calls are append-only within this pinned attempt. A failed
        # capacity check may rule out later actions of the same size, never authorize one.
        calls_left: int | None = None
        remaining = 0
        with tempfile.TemporaryDirectory(prefix="omniocr-rp-") as tmp:
            for d, actions in dispatch_groups(ranked, caps, used, withheld=bool(withheld)):
                if d.diagnosis_id in resolved:
                    continue
                if withheld:
                    human.add(d.diagnosis_id)
                    records.append(
                        _repair_record(
                            d,
                            RepairAction("human_review", d.diagnosis_id, {}, 0, withheld),
                            "handed_to_human",
                            withheld,
                        )
                    )
                    continue
                for act in actions:
                    if act.kind == "human_review":
                        human.add(d.diagnosis_id)
                        records.append(_repair_record(d, act, "handed_to_human", "cascade_end"))
                        break
                    if act.kind == "native_text_roi":
                        continue
                    if self.q.is_cancelled(lease):
                        raise LateResult(lease.item_id)
                    page = pages.get(d.page_index)
                    if page is None:
                        records.append(_repair_record(d, act, "skipped", "page_not_rendered"))
                        break
                    crop = (
                        _clip_roi(d.region, page["width_px"], page["height_px"])
                        if d.kind in ("vertical_stack", "price_band", "date_band")
                        else _pad_roi(d.region, page["width_px"], page["height_px"])
                    )
                    if (
                        d.kind == "missing_region"
                        and act.params["engine"] == "E04"
                        and act.params.get("variant") == "CV22"
                        and d.region
                        and d.evidence.get("gap")
                    ):
                        crop = _extend_row_start(crop, d.region, d.evidence["gap"])
                    if d.kind in ("party_line", "name_line"):
                        left, top, crop_right, crop_bottom = crop
                        crop = (
                            left,
                            top,
                            min(page["width_px"], crop_right + (left - crop_right) % 5),
                            min(page["height_px"], crop_bottom + (top - crop_bottom) % 5),
                        )
                    page_opts = _language_options(opts, page)
                    engine = str(act.params["engine"])
                    if d.kind == "table_unread" and table_review_only(
                        mode, engine, recog["engines"].get(str(d.page_index), {})
                    ):
                        human.add(d.diagnosis_id)
                        review_reason = "audit_table_review"
                        records.append(
                            _repair_record(
                                d,
                                RepairAction("human_review", d.diagnosis_id, {}, 0, review_reason),
                                "handed_to_human",
                                review_reason,
                            )
                        )
                        break
                    if (d.page_index, engine) in uncertain:
                        records.append(_repair_record(d, act, "skipped", "unknown_delivery_pending"))
                        continue
                    fp = fingerprint(
                        act.kind,
                        engine,
                        crop,
                        page["deskew"]["ocr_sha256"] if d.kind == "party_line" else page["sha256"],
                        {
                            "variant": act.params.get("variant"),
                            "high_res_roi": opts.get("high_res_roi", False),
                            "layout": act.params.get("layout"),
                            "lang": page_opts["languages"],
                            "cfg": snap.get("digest"),
                        },
                    )
                    why = budget.check(d.diagnosis_id, d.page_index, fp, 1)
                    if why is not None:
                        records.append(_repair_record(d, act, "skipped", why))
                        if why == "deadline":
                            break
                        continue
                    cost = TOOL_COST["ocr.recognize_roi"] + TOOL_COST["revision.commit"]
                    needs_render = _uses_original_crop(opts, engine, page, act)
                    if needs_render:
                        if not _original_crop_fits(page, crop, self._limits(lease).max_pixels):
                            records.append(
                                _repair_record(d, act, "skipped", "variant_skipped:ROI_PIXEL_LIMIT")
                            )
                            continue
                        cost += TOOL_COST["page.render_roi"]
                    size = 1 + int(needs_render)
                    if calls_left is None or calls_left >= size:
                        with self.d.db.tenant_session(lease.scope) as s:
                            job = self._job(s, lease)
                            remaining = job.budget_units - budget_outstanding(s, lease.job_id)
                            calls_left = repair_broker.remaining_calls(s, job, lease.node_id, lease.attempt)
                    if calls_left < size:
                        records.append(_repair_record(d, act, "skipped", "agent_call_limit_reached"))
                        human.add(d.diagnosis_id)
                        continue
                    if remaining < cost:
                        records.append(_repair_record(d, act, "skipped", "job_budget_exhausted"))
                        human.add(d.diagnosis_id)
                        continue
                    self._authorize(
                        lease,
                        "ocr.recognize_roi",
                        f"{lease.job_id}:roi:{fp[:32]}",
                        {
                            "page": d.page_index,
                            "engine": engine,
                            "action": act.kind,
                            "round": budget.rounds.get(d.diagnosis_id, 0) + 1,
                        },
                    )
                    budget.charge(d.diagnosis_id, d.page_index, fp, 1)
                    t0 = time.monotonic()
                    outcome = self._roi_attempt(lease, tmp, page, render, crop, engine, act, page_opts)
                    rec = _repair_record(d, act, outcome["status"], outcome.get("reason"))
                    rec.update(
                        input_revision_sha=rev_sha,
                        roi=list(crop),
                        engine=engine,
                        fingerprint=fp,
                        budget_after={
                            "page_calls_left": budget.page_cap.get(d.page_index),
                            "charged": budget.charged,
                        },
                        elapsed_ms=int((time.monotonic() - t0) * 1000),
                        candidate_ids=[c["data"]["candidate_id"] for c in outcome.get("cands", [])],
                        raw_artifact_id=outcome.get("raw_artifact_id"),
                        coordinate_mapping=outcome.get("projection"),
                        invocation_id=outcome.get("invocation_id"),
                        raster=outcome.get("raster"),
                    )
                    reason = outcome.get("reason")
                    if str(reason).split(":", 1)[0] == "UNKNOWN_DELIVERY":
                        uncertain.add((d.page_index, engine))
                    self._tool_result(
                        lease,
                        f"{lease.job_id}:roi:{fp[:32]}",
                        ToolResult(
                            outcome["status"],
                            invocation_id=outcome.get("invocation_id"),
                            evidence_refs=tuple(c["data"]["candidate_id"] for c in outcome.get("cands", [])),
                            artifact_refs=tuple(r for r in (outcome.get("raw_artifact_id"),) if r),
                            reason_code=reason,
                            retryable=reason in {c.value for c in TRANSIENT},
                            billable_units=0
                            if outcome["status"] == "skipped" or outcome.get("reused")
                            else TOOL_COST.get("ocr.recognize_roi", 0),
                            elapsed_ms=rec["elapsed_ms"],
                            truncated=reason == EngineErrorCode.TRUNCATED.value,
                        ),
                    )
                    cands = outcome.get("cands", [])
                    if outcome["status"] == "ok":
                        raw_candidates = cands
                        if d.kind == "table_unread" and d.region is not None:
                            cands = _table_candidates(raw_candidates, d.region)
                            inside_lines = sum(c["data"]["granularity"] == "line" for c in cands)
                            rec["table_scope"] = {
                                "inside_lines": inside_lines,
                                "excluded_lines": sum(
                                    c["data"]["granularity"] == "line" for c in raw_candidates
                                )
                                - inside_lines,
                            }
                        lines = [
                            NewLine(
                                c["data"]["candidate_id"],
                                c["data"]["text"],
                                _bbox(c["data"]["polygon"]) if c["data"]["polygon"] else None,
                                outcome.get("lineage"),
                            )
                            for c in cands
                            if c["data"]["granularity"] == "line"
                        ]
                        if d.kind in ("price_band", "date_band"):
                            signing = d.kind == "date_band"
                            texts = [ln.text for ln in lines]
                            paired = (
                                (
                                    date_band.regional_date(texts)
                                    if signing
                                    else mobile_band.price_reading(
                                        texts,
                                        [row["data"]["polygon"] for row in cands],
                                        agreement=bool(
                                            price_field and AGREEMENT_SCOPE in price_field.get("reasons", [])
                                        ),
                                    )
                                    if engine == "E10"
                                    else regional_reading(texts)
                                )
                                if 1 <= len(texts) <= 32
                                else None
                            )
                            if paired:
                                region: dict[str, Any] = {
                                    "page_index": d.page_index,
                                    "atom_id": d.atom_ids[0],
                                    "roi": list(crop),
                                    "candidate_ids": [ln.candidate_id for ln in lines],
                                }
                                if engine == "E10":
                                    region["engine"] = "E10"
                                    region["invocation_id"] = outcome["invocation_id"]
                                    proof = mobile_band.digest(
                                        region, [c["data"] for c in cands], signing=signing
                                    )
                                    if not proof:
                                        raise StageFailure("INVALID_HANDOFF", "invalid mobile ROI references")
                                    region["digest"] = proof
                                else:
                                    region["digest"] = (
                                        date_band.reading_digest(texts, region)
                                        if signing
                                        else reading_digest(texts)
                                    )
                                (date_bands if signing else price_bands).append(region)
                            if signing:
                                band_reason = "date_band_" + (paired["status"] if paired else "inconclusive")
                            elif paired:
                                band_reason = {
                                    "ambiguous": "price_band_punctuation",
                                    "unclear_digits": "price_band_punctuation",
                                    "unpaired": "price_band_unpaired",
                                    "region_only": "price_band_image",
                                }.get(paired["status"], "price_band_pair")
                            else:
                                band_reason = "price_band_inconclusive"
                            rec.update(status="proposed" if paired else "rejected", reason=band_reason)
                            for c in raw_candidates:
                                c["data"]["repair_attempt_id"] = rec["attempt_id"]
                                c["data"]["repair_accepted"] = False
                            new_cands.extend(raw_candidates)
                            records.append(rec)
                            continue
                        if d.kind in ("name_line", "format_line"):
                            is_format = d.kind == "format_line"
                            proposed = False
                            if len(lines) == 1 and d.region and lines[0].box:
                                line = lines[0]
                                original = name_sources[d.atom_ids[0]]
                                alternative: dict[str, Any] | tuple[str, int] | None
                                if is_format:
                                    field = next(f for f in ext["fields"] if f["name"] == d.evidence["field"])
                                    alternative = alternate_format(
                                        field, original, line.text, d.region, lines[0].box
                                    )
                                else:
                                    alternative = alternate_name(
                                        d.evidence["role"],
                                        original,
                                        line.text,
                                        d.evidence["ranges"],
                                        d.region,
                                        lines[0].box,
                                    )
                                if alternative:
                                    (format_rereads if is_format else name_rereads).append(
                                        {
                                            "page_index": d.page_index,
                                            "source_candidate_id": d.evidence["source_candidate_id"],
                                            "candidate_id": line.candidate_id,
                                        }
                                    )
                                    proposed = True
                            rec.update(
                                status="proposed" if proposed else "rejected",
                                reason=("format" if is_format else "name")
                                + ("_difference" if proposed else "_no_alternative"),
                            )
                            for c in raw_candidates:
                                c["data"]["repair_attempt_id"] = rec["attempt_id"]
                                c["data"]["repair_accepted"] = False
                            new_cands.extend(raw_candidates)
                            records.append(rec)
                            continue
                        if d.kind == "cny_words":
                            source = written_sources[d.atom_ids[0]]
                            proposed = False
                            if (
                                len(raw_candidates) == 1
                                and d.region
                                and verified_reading(source.text, d.region, raw_candidates[0]["data"])
                            ):
                                written_rereads.append(
                                    {
                                        "page_index": d.page_index,
                                        "source_candidate_id": d.evidence["source_candidate_id"],
                                        "candidate_id": raw_candidates[0]["data"]["candidate_id"],
                                    }
                                )
                                proposed = True
                            rec.update(
                                status="proposed" if proposed else "rejected",
                                reason="written_review_only" if proposed else "written_abstain",
                            )
                            for c in raw_candidates:
                                c["data"]["repair_attempt_id"] = rec["attempt_id"]
                                c["data"]["repair_accepted"] = False
                            new_cands.extend(raw_candidates)
                            records.append(rec)
                            continue
                        if d.kind == "amount_digit":
                            original = numeric_rows[d.atom_ids[0]][1]
                            # A second pass through the same model can guide review only.
                            proposed = False
                            if len(lines) == 1 and lines[0].box and d.region:
                                line = lines[0]
                                x, y, right, bottom = lines[0].box
                                x0, y0, x1, y1 = d.region
                                if (
                                    x0 <= (x + right) / 2 <= x1
                                    and y0 <= (y + bottom) / 2 <= y1
                                    and (
                                        leading_digit_candidate(original, line.text)
                                        or invoice_total_candidate(
                                            original,
                                            line.text,
                                            (
                                                (a.text, bool(a.polygon and a.candidate_ids))
                                                for p in rev.pages
                                                if p.page_index == d.page_index
                                                for a in p.atoms
                                                if a.kind == "line"
                                            ),
                                        )
                                    )
                                ):
                                    amount_rereads.append(
                                        {
                                            "page_index": d.page_index,
                                            "source_candidate_id": d.evidence["source_candidate_id"],
                                            "candidate_id": line.candidate_id,
                                        }
                                    )
                                    proposed = True
                            rec.update(
                                status="proposed" if proposed else "rejected",
                                reason=(
                                    "amount_prefix_review"
                                    if PREFIX_ALERT in d.reason_codes
                                    else "amount_review_only"
                                )
                                if proposed
                                else "amount_no_match",
                            )
                            for c in raw_candidates:
                                c["data"]["repair_attempt_id"] = rec["attempt_id"]
                                c["data"]["repair_accepted"] = False
                            new_cands.extend(raw_candidates)
                            records.append(rec)
                            continue
                        if d.kind == "table_unread":
                            word_evidence = [c for c in cands if c["data"]["granularity"] == "word"]
                            verdict = accept_table_cells(
                                [tuple(c) for c in d.evidence["cells"]],
                                int(d.evidence["filled"]),
                                [
                                    _bbox(c["data"]["polygon"])
                                    for c in cands
                                    if c["data"]["polygon"] and c["data"]["text"].strip()
                                ],
                                protected=[
                                    (tuple(p["box"]), p["text"]) for p in d.evidence["protected_cells"]
                                ],
                                recognized=[
                                    (_bbox(c["data"]["polygon"]), c["data"]["text"])
                                    for c in word_evidence
                                    if c["data"]["polygon"]
                                ],
                                recognized_lines=[(ln.box, ln.text) for ln in lines if ln.box is not None],
                            )
                        elif d.kind == "vertical_stack":
                            verdict = accept_vertical_stack(int(outcome.get("glyphs") or 0), crop, lines)
                        elif d.kind == "party_line" and d.region is not None:
                            verdict = accept_party_line(d.region, crop, lines, d.evidence["missing"])
                        elif d.kind == "invoice_label" and d.region is not None:
                            verdict = accept_invoice_label(
                                *numeric_rows[d.atom_ids[0]], d.evidence["gap"], crop, lines
                            )
                        elif d.kind == "missing_region" and d.region is not None:
                            gap = tuple(d.evidence.get("gap") or d.region)
                            verdict = accept_missing_region(
                                (gap[0], gap[1], gap[2], gap[3]),
                                crop,
                                lines,
                                row_chars=int(d.evidence.get("row_chars") or 0),
                                protected_rows=[numeric_rows[k] for k in d.atom_ids if k in numeric_rows],
                            )
                        else:
                            verdict = accept_conflict_evidence(used, lines)
                        rec.update(
                            status="accepted" if verdict.accepted else "rejected",
                            reason=verdict.reason,
                            evidence_change=verdict.evidence_change,
                        )
                        eligible_ids = {c["data"]["candidate_id"] for c in cands}
                        for c in raw_candidates:
                            c["data"]["repair_attempt_id"] = rec["attempt_id"]
                            c["data"]["repair_accepted"] = (
                                verdict.accepted and c["data"]["candidate_id"] in eligible_ids
                            )
                        new_cands.extend(raw_candidates)
                        records.append(rec)
                        if verdict.accepted:
                            accepted.extend(cands)
                            resolved.add(d.diagnosis_id)
                            if d.kind == "vertical_stack":
                                reread.append((d.page_index, engine, crop, cands[0]["attempt_id"]))
                            elif d.kind in ("missing_region", "invoice_label", "party_line"):
                                row_replacements.update((aid, engine) for aid in d.atom_ids)
                            elif d.kind == "table_unread":
                                # The padded crop is OCR context, never authority over neighbouring lines.
                                table_box = _clip_roi(d.region, page["width_px"], page["height_px"])
                                reread.append((d.page_index, engine, table_box, None))
                            break
                    else:
                        records.append(rec)
        exit_reason = _repair_exit(diags, resolved, human, records)
        limited = _limited_diagnoses(records, resolved)
        gaps = gap_coverage(diags, records)
        record_art = self._put(
            lease,
            json.dumps(
                {
                    "policy_version": POLICY_VERSION,
                    "actor": "machine",
                    "attempts": records,
                    "diagnoses": [d.to_json() for d in ranked],
                    "skipped_steps": caps.skipped,
                },
                ensure_ascii=False,
                sort_keys=True,
            ).encode(),
            "repair_record",
            "application/json",
            parent_id=self._prev(lease, "reconcile")["draft_ir_artifact_id"],
        )
        out: dict[str, Any] = {
            "format_rereads": format_rereads,
            "regional_stops": _regional_stops(records),
            **({"limited": limited} if limited else {}),
            **({"gap_coverage": gaps} if gaps else {}),
            "date_bands": date_bands,
            "price_bands": price_bands,
            "name_rereads": name_rereads,
            "amount_rereads": amount_rereads,
            "written_rereads": written_rereads,
            "diagnoses": len(diags),
            "attempts": sum(1 for r in records if r["status"] not in ("skipped", "handed_to_human")),
            "accepted": len({r["diagnosis_id"] for r in records if r["status"] == "accepted"}),
            "exit_reason": exit_reason,
            "record_artifact_id": record_art.id,
            "repaired_ir_artifact_id": None,
            "repaired_ir_sha256": None,
            "fields": None,
            "verification": None,
        }
        if accepted:
            new_rev = self._re_reconcile(
                lease, rev, render, recog, accepted, opts, reread, frozenset(row_replacements)
            )
            problems = validate_structure(new_rev)
            if problems:
                raise StageFailure("IR_INVALID", "; ".join(problems[:5]))
            blob = json.dumps(new_rev.model_dump(mode="json"), ensure_ascii=False, sort_keys=True).encode()
            art = self._put(
                lease,
                blob,
                "draft_ir",
                "application/json",
                parent_id=self._prev(lease, "reconcile")["draft_ir_artifact_id"],
            )
            if opts.get("body_rules"):
                updated = body_route.after_repair(opts, new_rev, decision)
                out["body_route"] = updated.model_dump(mode="json")
                opts = body_route.selected(lease.payload["options"], updated)
            fields, _ = self._extract(lease, new_rev, arts, opts, draft_id=art.id)
            risky = [
                a.atom_id
                for p in new_rev.pages
                for a in p.atoms
                if a.is_text_unit and is_instruction_like(a.text)
            ]
            out.update(
                repaired_ir_artifact_id=art.id,
                repaired_ir_sha256=art.sha256,
                fields=fields,
                verification=self._verify_revision(lease, new_rev, fields, risky, admit_revision(new_rev)),
            )

        def hook(s: Session, job: Job) -> None:
            for c in new_cands:
                data = dict(c["data"])
                data["parent_candidate_id"] = c["parent"]
                s.add(
                    CandidateRow(
                        id=data["candidate_id"],
                        tenant_id=job.tenant_id,
                        job_id=job.id,
                        page_index=c["page_index"],
                        engine_id=c["engine_id"],
                        attempt_id=c["attempt_id"],
                        data=data,
                    )
                )

        return StageOutput(NodeStatus.SUCCEEDED, out, hook)

    def _original_crop(
        self,
        lease: Lease,
        page: dict[str, Any],
        render: dict[str, Any],
        crop: tuple[int, int, int, int],
        path: Path,
    ) -> dict[str, Any]:
        """Read the original, bounded to one diagnosed region, under a separate pinned render grant."""
        x0, y0, x1, y1 = crop
        args = {"page": page["index"], "dpi": 400, "left": x0, "top": y0, "right": x1, "bottom": y1}
        key = f"{lease.job_id}:hd:{page['index']}:{x0}:{y0}:{x1}:{y1}"
        self._authorize(lease, "page.render_roi", key, args)
        limit = min(self._limits(lease).max_pixels, 4_500_000)
        if not _original_crop_fits(page, crop, limit):
            self._tool_result(lease, key, ToolResult("skipped", reason_code="ROI_PIXEL_LIMIT"))
            return {"variant_skipped": "ROI_PIXEL_LIMIT"}
        with self.d.db.tenant_session(lease.scope) as s:
            doc = self._job_document(s, lease)
            if doc.media_type != "application/pdf":
                raise StageFailure("INVALID_HANDOFF", "original ROI requires PDF")
            source_id = doc.source_artifact_id
        source, data = self._read_artifact(lease, source_id)
        if source.sha256 != render["source_sha256"]:
            raise StageFailure("INVALID_HANDOFF", "source digest changed")
        pdf = path.parent / "source.pdf"
        if not pdf.exists():
            pdf.write_bytes(data)
        skew_angle = (page.get("deskew") or {}).get("angle_ccw", 0)
        try:
            info = run_worker(
                [
                    "roi_pixel_turn" if page.get("orientation") and page.get("applied_turn") else "roi",
                    str(pdf),
                    str(page["index"]),
                    "200",
                    "400",
                    *map(str, crop),
                    str(limit),
                    str(path),
                    *([str(page.get("applied_turn", 0))] if page.get("applied_turn") or skew_angle else []),
                    *([str(skew_angle)] if skew_angle else []),
                ],
                self.d.sandbox,
            )
        except SandboxError as err:
            self._tool_result(lease, key, ToolResult("failed", reason_code=err.code))
            raise
        if (
            info.get("angle_ccw", 0) != skew_angle
            or abs(info["width_px"] - 2 * (x1 - x0)) > 1
            or abs(info["height_px"] - 2 * (y1 - y0)) > 1
            or info["width_px"] * info["height_px"] > limit
        ):
            raise StageFailure("INVALID_HANDOFF", "crop dimensions changed")
        tile = self._put(lease, path, "render", "image/png", parent_id=source.id)
        self._tool_result(
            lease,
            key,
            ToolResult("ok", artifact_refs=(tile.id,), billable_units=TOOL_COST["page.render_roi"]),
        )
        return {
            **info,
            "factor": 2.0,
            "projection": {
                "version": "pdf-roi-v1",
                **({"content_domain": info["content_domain"]} if "content_domain" in info else {}),
                **({"angle_ccw": skew_angle, "source_window": info["source_window"]} if skew_angle else {}),
                "applied_turn": page.get("applied_turn", 0),
                "source_artifact_id": source.id,
                "input_artifact_id": tile.id,
                "source_sha256": source.sha256,
                "input_sha256": tile.sha256,
                "page_index": page["index"],
                "base_dpi": 200,
                "dpi": 400,
                "domain": [0, 0, info["width_px"], info["height_px"]],
                "base_roi": list(crop),
                "roi_to_base": info["roi_to_base"],
            },
        }

    def _roi_attempt(
        self,
        lease: Lease,
        tmp: str,
        page: dict[str, Any],
        render: dict[str, Any],
        crop: tuple[int, int, int, int],
        engine: str,
        act: RepairAction,
        opts: dict[str, Any],
    ) -> dict[str, Any]:
        if act.params.get("variant") == "CONTRACT_LINE":
            variant_id = (page.get("deskew") or {}).get("recovery_artifact_id")
            if not variant_id or engine != "E09" or getattr(self.d.providers[engine], "remote", False):
                raise ContextViolation("CONTEXT_ACCESS_DENIED", "local scan required")
            art, png = self._read_artifact(lease, variant_id, variant_page=page, repair_action=act)
        else:
            art, png = self._read_artifact(lease, page["artifact_id"])
        x0, y0, x1, y1 = crop
        src = Path(tmp) / f"page-{page['index']}-{art.sha256}.png"
        if not src.exists():
            src.write_bytes(png)
        variant_op = str(act.params.get("variant") or "none")
        path = Path(tmp) / f"roi-{page['index']}-{x0}-{y0}-{x1}-{y1}-{variant_op}.png"
        original = _uses_original_crop(opts, engine, page, act)
        try:
            if original:
                variant_op = "PDF400"
                info = self._original_crop(lease, page, render, crop, path)
            else:
                info = run_worker(
                    [
                        "crop",
                        str(src),
                        str(x0),
                        str(y0),
                        str(x1),
                        str(y1),
                        variant_op,
                        str(self._limits(lease).max_pixels),
                        str(path),
                    ],
                    self.d.sandbox,
                )
        except SandboxError as exc:
            return {"status": "failed", "reason": exc.code}
        if info.get("variant_skipped"):
            return {"status": "skipped", "reason": f"variant_skipped:{info['variant_skipped']}"}
        factor = float(info["factor"])
        variant = "original" if variant_op == "none" else f"{variant_op}x{factor:.2f}"
        roi_w, roi_h = int(info["width_px"]), int(info["height_px"])
        provider = self.d.providers[engine]
        assert self.d.breakers is not None
        breaker = self.d.breakers.get(engine)
        layout = str(act.params.get("layout") or "page")
        params = {"languages": opts["languages"], "roi": list(crop), "variant": variant_op}
        if variant_op == "CV24":
            params["rule_policy"] = "grid-projections-v2"
        spacing_version = _spacing_version(engine, opts, layout)
        if spacing_version:
            params["word_spacing"] = spacing_version
        projection = info.get("projection")
        if variant_op == "CONTRACT_LINE":
            if factor != 0.8 or (roi_w * 5, roi_h * 5) != ((x1 - x0) * 4, (y1 - y0) * 4):
                raise StageFailure("INVALID_HANDOFF", "inconsistent contract line mapping")
            sample = self._put(lease, path, "render", "image/png", parent_id=art.id)
            projection = {
                "version": "contract-line-v1",
                "source_artifact_id": art.id,
                "source_sha256": art.sha256,
                "input_artifact_id": sample.id,
                "input_sha256": sample.sha256,
                "domain": [0, 0, roi_w, roi_h],
                "roi_to_base": [[1.25, 0, x0], [0, 1.25, y0], [0, 0, 1]],
            }
        if info.get("slots"):
            strip = self._put(lease, path, "render", "image/png", parent_id=art.id)
            projection = {
                "version": PROJECTION_VERSION,
                "source_artifact_id": art.id,
                "input_artifact_id": strip.id,
                "source_sha256": art.sha256,
                "input_sha256": strip.sha256,
                "roi": list(crop),
                "slots": info["slots"],
                "semantics": "source_glyph_envelope; no character boxes inferred",
            }
            params["slot_digest"] = hashlib.sha256(json.dumps(info["slots"]).encode()).hexdigest()
        if projection is None:
            if (
                variant_op not in ("none", "CV22", "CV24", "NAME_LINE")
                or (
                    variant_op == "NAME_LINE"
                    and (factor != 0.6 or (roi_w * 5, roi_h * 5) != ((x1 - x0) * 3, (y1 - y0) * 3))
                )
                or roi_w != round((x1 - x0) * factor)
                or roi_h != round((y1 - y0) * factor)
                or min(roi_w, roi_h) <= 0
            ):
                raise StageFailure("INVALID_HANDOFF", "inconsistent raster crop dimensions")
            tile = self._put(lease, path, "render", "image/png", parent_id=art.id)
            projection = {
                "version": "raster-roi-v1",
                "source_artifact_id": art.id,
                "source_sha256": art.sha256,
                "input_artifact_id": tile.id,
                "input_sha256": tile.sha256,
                "base_roi": list(crop),
                "domain": [0, 0, roi_w, roi_h],
                "roi_to_base": [[(x1 - x0) / roi_w, 0, x0], [0, (y1 - y0) / roi_h, y0], [0, 0, 1]],
            }
        params["projection_version"] = projection["version"]
        params["input_sha256"] = projection["input_sha256"]
        # Charge the actual engine raster against the repair context as well as the page it came from.
        try:
            raster_art, _ = self._read_artifact(lease, projection["input_artifact_id"])
        except StageFailure as exc:
            if exc.code in {"CONTEXT_BUDGET_EXHAUSTED", "CONTEXT_REQUIRED_UNIT_TOO_LARGE"}:
                return {"status": "skipped", "reason": exc.code}
            raise
        if (
            raster_art.job_id != lease.job_id
            or raster_art.visible
            or raster_art.media_type != "image/png"
            or raster_art.parent_artifact_id != projection["source_artifact_id"]
            or raster_art.sha256 != projection["input_sha256"]
        ):
            raise StageFailure("INVALID_HANDOFF", "unbound raster input")
        # CV22 rounds the two output dimensions separately. Invert the actual edge ratios.
        scale_xy = (roi_w / (x1 - x0), roi_h / (y1 - y0)) if variant_op == "CV22" else (factor, factor)
        if layout != "page":
            params["layout"] = layout
        if layout == "cny_words":
            params["print_templates"] = cny_glyphs.fingerprint()
            variant = cny_glyphs.VERSION
        pin = PageInput(
            path,
            roi_w,
            roi_h,
            info.get("dpi", page["dpi"]),
            page["index"],
            render["source_sha256"],
            opts["languages"],
            input_variant=variant,
            roi=crop,
            page_size=(page["width_px"], page["height_px"]),
            layout="cny_words"
            if layout == "cny_words"
            else "amount"
            if layout == "amount"
            else "line"
            if layout == "line"
            else "page",
            mixed_contract_spacing=spacing_version == SPACING_VERSION,
        )
        raster = RasterInput.describe(pin, raster_art.sha256, raster_art.size_bytes)
        if engine == "E10":
            from omniocr.engines.ppv5 import MobileCPU

            if not (
                isinstance(provider, MobileCPU) and original and act.policy_version in mobile_band.POLICIES
            ):
                raise StageFailure("INVALID_HANDOFF", "invalid mobile repair policy")
            params["regional_policy"] = act.policy_version
        if act.policy_version in (BAND_VERSION, date_band.VERSION) and isinstance(provider, ContractGLM):
            params["regional_policy"] = act.policy_version
            if blocker := provider.regional_blocker(
                pin, art.sha256, raster.size, signing=act.policy_version == date_band.VERSION
            ):
                return {"status": "skipped", "reason": blocker}
        pinned_version = cny_glyphs.VERSION if layout == "cny_words" else provider.version()
        rfp = request_fingerprint("ocr.recognize_roi", engine, pinned_version, params)
        digest = raster.digest(rfp)
        inv = self._ledger().begin(
            lease,
            key=work_key(
                lease.scope,
                lease.job_id,
                "repair",
                f"roi:{page['index']}:{engine}",
                _wire_digest(art.sha256, params),
            ),
            request_fp=rfp,
            tool="ocr.recognize_roi",
            provider=engine,
            delivery="remote" if getattr(provider, "remote", False) else "local",
        )
        receipt: dict[str, Any] = {"invocation_id": inv.invocation_id}
        if inv.blocked:
            return {**receipt, "status": "failed", "reason": inv.blocked}
        if inv.reuse_artifact_id:
            res, raw_id = self._load_engine_result(lease, inv.reuse_artifact_id)
            out = self._roi_candidates(lease, page, res, raw_id, scale_xy, x0, y0, info.get("slots"))
            return {
                **out,
                **receipt,
                "reused": True,
                "projection": projection,
                "raster": {
                    "state": "reused",
                    "variant": variant_op,
                    "width": roi_w,
                    "height": roi_h,
                    "bytes": raster.size,
                },
            }
        if RasterInput.measure(pin) != raster:
            self._ledger().failed(lease, inv.invocation_id, "EVIDENCE_DIGEST_MISMATCH", 0)
            raise StageFailure("EVIDENCE_DIGEST_MISMATCH", "region changed before dispatch")
        if self.q.is_cancelled(lease):
            raise LateResult(lease.item_id)
        if not breaker.allow():
            self._ledger().failed(lease, inv.invocation_id, EngineErrorCode.CIRCUIT_OPEN.value, 0)
            return {**receipt, "status": "failed", "reason": EngineErrorCode.CIRCUIT_OPEN.value}
        self._ledger().sent(lease, inv.invocation_id, digest, [raster_art.id])
        receipt.update(
            projection=projection,
            raster={
                "state": "sent",
                "variant": variant_op,
                "width": roi_w,
                "height": roi_h,
                "bytes": raster.size,
            },
        )
        try:
            if engine == "E10" and isinstance(provider, MobileCPU):
                res = provider.recognize_band(pin, self.d.engine_timeout_s)
            elif act.policy_version == date_band.VERSION and isinstance(provider, ContractGLM):
                res = provider.recognize_date_band(pin, png, self.d.engine_timeout_s)
            elif act.policy_version == BAND_VERSION and isinstance(provider, ContractGLM):
                res = provider.recognize_band(pin, png, self.d.engine_timeout_s)
            else:
                res = provider.recognize(pin, self.d.engine_timeout_s)
            check_result(res, pin, provider.capabilities(), pinned_version)
        except EngineError as exc:
            breaker.record_failure(exc)
            self._settle_failure(lease, inv.invocation_id, provider, exc)
            if getattr(provider, "remote", False) and exc.code is EngineErrorCode.TIMEOUT:
                return {**receipt, "status": "failed", "reason": "UNKNOWN_DELIVERY"}
            return {**receipt, "status": "failed", "reason": exc.code.value}
        breaker.record_success()
        raw = self._put(lease, res.raw_payload, "raw_response", res.raw_media_type, parent_id=art.id)
        result_art = self._put(
            lease,
            _engine_result_json(
                res,
                raw.id,
                page["index"],
                list(crop),
                variant_op,
                projection,
                raster=raster,
                invocation_id=inv.invocation_id,
                input_id=raster_art.id,
                manifest_id=self._receipts[lease.item_id][-1][0],
            ),
            "engine_result",
            "application/json",
            parent_id=art.id,
        )
        self._ledger().succeeded(lease, inv.invocation_id, result_art.id, 1)
        out = self._roi_candidates(lease, page, res, raw.id, scale_xy, x0, y0, info.get("slots"))
        receipt["raster"]["state"] = "response_recorded"
        return {**out, **receipt}

    def _roi_candidates(
        self,
        lease: Lease,
        page: dict[str, Any],
        res: EngineResult,
        raw_id: str,
        scale_xy: tuple[float, float],
        x0: int,
        y0: int,
        slots: list[list[int]] | None = None,
    ) -> dict[str, Any]:
        """``slots`` (VSTACK) map strip x-intervals to the source glyph boxes; a box overlapping no glyph
        stays unlocalized."""
        attempt = new_id("att")
        ids: list[str] = []
        cands: list[dict[str, Any]] = []
        for o in res.observations:
            cid = new_id("cand")
            poly: list[tuple[float, float]] | None = None
            if o.polygon and slots is not None:
                xs = [x for x, _ in o.polygon]
                src = map_back(slots, min(xs), max(xs))
                if src is not None:
                    bx0, by0, bx1, by1 = src
                    bx0, bx1, by0, by1 = bx0 + x0, bx1 + x0, by0 + y0, by1 + y0
                    poly = [(bx0, by0), (bx1, by0), (bx1, by1), (bx0, by1)]
            elif o.polygon:
                poly = [(x / scale_xy[0] + x0, y / scale_xy[1] + y0) for x, y in o.polygon]
            c = Candidate(
                candidate_id=cid,
                engine_id=res.engine_id,
                engine_version=res.engine_version,
                attempt_id=attempt,
                page_index=page["index"],
                granularity=o.granularity,
                text=o.text,
                polygon=poly,
                localization=("aligned" if slots is not None else "native") if poly else "unavailable",
                native_scores=[
                    NativeScore(engine_id=res.engine_id, name=n, value=v, scale=sc)
                    for n, v, sc in o.native_scores
                ],
                raw_artifact_id=raw_id,
            )
            parent = ids[o.parent_index] if o.parent_index is not None else None
            ids.append(cid)
            cands.append(
                {
                    "page_index": page["index"],
                    "engine_id": res.engine_id,
                    "attempt_id": attempt,
                    "parent": parent,
                    "lineage": res.lineage,
                    "data": c.model_dump(mode="json"),
                }
            )
        out = {"status": "ok", "cands": cands, "lineage": res.lineage, "raw_artifact_id": raw_id}
        return out | ({"glyphs": len(slots)} if slots is not None else {})

    def _re_reconcile(
        self,
        lease: Lease,
        rev: DocumentRevision,
        render: dict[str, Any],
        recog: dict[str, Any],
        accepted: list[dict[str, Any]],
        opts: dict[str, Any],
        reread: Sequence[tuple[int, str, tuple[int, int, int, int], str | None]] = (),
        row_replacements: frozenset[tuple[str, str]] = frozenset(),
    ) -> DocumentRevision:
        """Same arbitration as the reconcile stage, over original plus accepted repair candidates. New
        lines are slotted by vertical position among their engine's lines on the page. An accepted
        whole-table re-read supersedes, for selection only, the same engine's page-level lines inside
        that crop; they stay in the revision's candidates. An accepted vertical-stack read (tagged with
        its attempt) supersedes the same engine's other lines inside its column crop, earlier repair
        reads included. Independent engines' conflicting evidence remains active for arbitration."""
        with self.d.db.tenant_session(lease.scope) as s:
            rows = (
                s.execute(
                    select(CandidateRow)
                    .where(CandidateRow.job_id == lease.job_id)
                    .order_by(CandidateRow.page_index, CandidateRow.created_at)
                )
                .scalars()
                .all()
            )
            base = self._original_candidates(rows, render, recog)
        parent_of = {c["data"]["candidate_id"]: c["parent"] for c in accepted}
        extra = [{**c["data"], "parent_candidate_id": parent_of[c["data"]["candidate_id"]]} for c in accepted]
        merged = _merge_by_position(base, extra)
        superseded = frozenset(
            c["candidate_id"]
            for c in merged
            if c.get("granularity") == "line" and c.get("polygon")
            for page_index, engine, crop, attempt in reread
            if c["page_index"] == page_index
            and c["engine_id"] == engine
            and (
                c["engine_id"] == engine and "repair_attempt_id" not in c
                if attempt is None
                else c.get("attempt_id") != attempt
            )
            and _box_inside(_bbox(c["polygon"]), crop, 4.0)
        )
        if row_replacements:
            # Padding can include other text lines. Only the diagnosed row and the same
            # engine's candidates are superseded by a whole-row reread.
            engines_by_id = {c.candidate_id: c.engine_id for c in rev.candidates}
            superseded |= frozenset(
                cid
                for p in rev.pages
                for a in p.atoms
                for cid in a.candidate_ids
                if (a.atom_id, engines_by_id.get(cid, "")) in row_replacements
            )
        recog2 = json.loads(json.dumps(recog))
        for c in accepted:
            entry = recog2["engines"].setdefault(str(c["page_index"]), {}).get(c["engine_id"])
            if entry is None or entry.get("status") != "ok":
                recog2["engines"][str(c["page_index"])][c["engine_id"]] = {
                    "engine": c["engine_id"],
                    "status": "ok",
                    "lineage": c.get("lineage"),
                }
        engines = list(dict.fromkeys([*_fusion_engines(opts, recog2), *(c["engine_id"] for c in accepted)]))
        new_rev = reconcile(
            rev.document_id,
            render,
            recog2,
            merged,
            engines,
            self._prev(lease, "inspect"),
            opts.get("mode", "balanced"),
            superseded=superseded,
            native_groups=self._native_groups(lease, render, merged),
        )
        new_rev, tables = self._attach_tables(lease, new_rev, render)
        new_rev = attach_provider_tables(new_rev, recog2, tables, opts.get("mode") == "compare")
        columns = [(pi, engine, crop, att) for pi, engine, crop, att in reread if att is not None]
        return _mark_column_fragments(new_rev, columns, accepted) if columns else new_rev

    def stage_finalize(self, lease: Lease) -> StageOutput:
        assert self.d.kill is not None
        ks = self.d.kill.engaged("publish", "*", lease.scope.tenant_id)
        if ks is not None:
            raise StageFailure("PUBLISH_BLOCKED", f"kill switch {ks}")
        self._authorize(lease, "revision.commit", f"{lease.job_id}:commit", {})
        self._authorize(lease, "review.open", f"{lease.job_id}:review", {})
        ext = self._prev(lease, "extract")
        self._governance_check(lease, ext.get("extraction"))
        ver = self._prev(lease, "verify")
        split = None
        if lease.payload["options"].get("split"):
            pin, rev, arts, _ = self._split_input(lease)
            split = self._split_result(pin, ext)
            rep: dict[str, Any] = {
                "record_artifact_id": None,
                "accepted": 0,
                "exit_reason": "reused_revision",
            }
        else:
            rev, arts = self._draft(lease)
            rep = self._prev(lease, "repair")
        self._handoff_manifest(lease, [("fields", "extract", ext), ("verification", "verify", ver)])
        ext_fields = ext["fields"]
        if rep.get("repaired_ir_artifact_id"):
            art, blob = self._read_artifact(lease, rep["repaired_ir_artifact_id"])
            if art.sha256 != rep["repaired_ir_sha256"]:
                raise StageFailure("INVALID_HANDOFF", "repaired draft digest mismatch")
            ref = ContextRef("draft_ir", art.id, art.sha256, art.size_bytes)
            self._manifest(lease, [ref], [(ref, blob)])
            rev = DocumentRevision.model_validate(json.loads(blob))
            ext_fields, ver = rep["fields"], rep["verification"]
        if split:
            partial = any(p.outcome != "ok" for p in rev.pages) or any(
                not r.template or r.failures for r in split.ranges
            )
        else:
            render = self._prev(lease, "render")
            recog = self._prev(lease, "recognize")
            partial = any(p.get("failed") for p in render["pages"]) or any(
                e["status"] != "ok" for pg in recog["engines"].values() for e in pg.values()
            )
        body = ext.get("body_route")
        if body and rep.get("repaired_ir_artifact_id"):
            revised = body_route.after_repair(
                lease.payload["options"], rev, body_route.Decision.model_validate(body)
            )
            body = revised.model_dump(mode="json")
            if rep.get("body_route") != body or (not revised.label and ext_fields):
                raise StageFailure("INVALID_HANDOFF", "invalid repaired body classification")
        if body and not body["label"]:
            ext = {**ext, "extraction": None}
            partial = True
        route = ext.get("template_route")
        if route and not route["label"]:
            partial = True
        visible_ids = list(arts.values())

        def hook(s: Session, job: Job) -> None:
            doc = s.execute(
                select(Document)
                .where(Document.tenant_id == job.tenant_id, Document.id == job.document_id)
                .with_for_update()
            ).scalar_one()
            s.refresh(job, attribute_names=["authorization_epoch"], with_for_update={"read": True})
            if doc.deleted_at is not None or job.authorization_epoch != lease.payload.get(
                "authorization_epoch"
            ):
                raise LateResult(lease.item_id)
            denied = Broker.access_denial(
                s, job, lease.scope.tenant_id, lease.payload.get("authorization_epoch"), publishing=True
            )
            if denied:
                raise StageFailure("POLICY_DENIED", denied)
            last = s.execute(
                select(RevisionRow.revision)
                .where(RevisionRow.tenant_id == job.tenant_id, RevisionRow.document_id == job.document_id)
                .order_by(RevisionRow.revision.desc())
                .limit(1)
            ).scalar()
            if split and last != split.source_revision:
                raise StageFailure("STALE_SPLIT", "source revision is no longer current")
            number = (last or 0) + 1
            final = rev.model_copy(
                update={
                    "revision": number,
                    "produced_by_job": job.id,
                    **({"parent_revision": split.source_revision} if split else {}),
                }
            )
            fields = [
                {**f, "evidence": [{**ev, "revision": number} for ev in f["evidence"]]} for f in ext_fields
            ]
            invalid_alts = {r["target"] for r in ver["reviews"] if "ALTERNATIVE_UNGROUNDED" in r["reasons"]}
            withheld = {
                r["target"]: AMOUNT_ALERTS.intersection(r["reasons"])
                for r in ver["reviews"]
                if AMOUNT_ALERTS.intersection(r["reasons"])
            }
            for f in fields:
                if holds := withheld.get(f"field:{f['name']}"):
                    f.update(
                        normalized=None,
                        disposition="needs_review",
                        reasons=sorted({*f.get("reasons", []), *holds}),
                    )
                if words := f.get("cny_check"):
                    f["cny_check"] = dict(words)
                    for key in ("citation", "ending_citation"):
                        if key in words:
                            f["cny_check"][key] = {**words[key], "revision": number}
                    if continuation := words.get("continuation"):
                        f["cny_check"]["continuation"] = {
                            **continuation,
                            "citation": {**continuation["citation"], "revision": number},
                        }
                    if marker := words.get("tax_marker"):
                        f["cny_check"]["tax_marker"] = {
                            **marker,
                            "citation": {**marker["citation"], "revision": number},
                        }
                    if header := words.get("header"):
                        f["cny_check"]["header"] = {
                            **header,
                            "citation": {**header["citation"], "revision": number},
                        }
                if "alternatives" in f:
                    f["alternatives"] = [dict(alt) for alt in f["alternatives"]]
                for alt in f.get("alternatives", []):
                    if f"field:{f['name']}" in invalid_alts:
                        alt.pop("citation", None)
                    elif alt.get("citation"):
                        alt["citation"] = {**alt["citation"], "revision": number}
            bundle = {
                "document": final.model_dump(mode="json"),
                "fields": fields,
                "verification": {k: v for k, v in ver.items()},
                "security": {"denied_document_tools": ext["denied_document_tools"]},
                "repair": {
                    "record_artifact_id": rep["record_artifact_id"],
                    "exit_reason": rep["exit_reason"],
                    "accepted": rep["accepted"],
                    **({"written_rereads": rep["written_rereads"]} if rep.get("written_rereads") else {}),
                    **({"date_bands": rep["date_bands"]} if rep.get("date_bands") else {}),
                    **({"price_bands": rep["price_bands"]} if rep.get("price_bands") else {}),
                    **({"format_rereads": rep["format_rereads"]} if rep.get("format_rereads") else {}),
                    **({"name_rereads": rep["name_rereads"]} if rep.get("name_rereads") else {}),
                    **({"amount_rereads": rep["amount_rereads"]} if rep.get("amount_rereads") else {}),
                },
                "page_artifacts": {str(k): v for k, v in arts.items()},
            }
            if doc.media_type in office.OFFICE.values():
                if split:
                    prior = s.execute(
                        select(RevisionRow).where(
                            RevisionRow.tenant_id == job.tenant_id,
                            RevisionRow.document_id == doc.id,
                            RevisionRow.revision == split.source_revision,
                        )
                    ).scalar_one()
                    bundle["office_pdf"] = prior.ir["office_pdf"]
                else:
                    inspect_result = s.execute(
                        select(WorkItem.result)
                        .where(
                            WorkItem.job_id == job.id,
                            WorkItem.node_id == "inspect",
                            WorkItem.status == "succeeded",
                        )
                        .order_by(WorkItem.attempt.desc())
                        .limit(1)
                    ).scalar_one()
                    bundle["office_pdf"] = {
                        **inspect_result["office_pdf"],
                        "job_id": job.id,
                        "media_type": doc.media_type,
                    }
            if ext.get("extraction"):
                bundle["extraction"] = ext["extraction"]
            if not split and job.profile == "cpu":
                selected = {}
                for key, result in recog["engines"].items():
                    info = recog["routes"].get(key, {}).get("analysis") or {}
                    if not any(
                        result.get(eid, {}).get("status") == "ok" for eid in ("E09", "E10")
                    ) or not info.get("language"):
                        continue
                    selected[key] = {
                        "language": info["language"],
                        "source": "manual"
                        if info.get("manual_language")
                        else "auto"
                        if info.get("script")
                        else "fixed",
                    }
                if selected:
                    bundle["page_languages"] = selected
                    bundle["language_summary"] = {
                        name: sum(item["language"] == name for item in selected.values())
                        for name in ("eng", "chi_sim", "chi_sim+eng", "eng+chi_sim")
                        if name != "eng+chi_sim"
                        or any(item["language"] == name for item in selected.values())
                    }
            if any(p.deskew for p in final.pages):
                bundle["deskew_summary"] = {
                    "checked": sum(p.deskew is not None for p in final.pages),
                    "corrected": sum(bool(p.deskew and p.deskew.angle_ccw) for p in final.pages),
                    **(
                        {
                            "recovered": sum(
                                bool(p.deskew and p.deskew.recovery_artifact_id) for p in final.pages
                            )
                        }
                        if any(p.deskew and p.deskew.recovery for p in final.pages)
                        else {}
                    ),
                }
            if any(p.orientation for p in final.pages):
                bundle["orientation_summary"] = {
                    "checked": sum(p.orientation is not None for p in final.pages),
                    "corrected": sum(bool(p.orientation and p.applied_turn) for p in final.pages),
                    "unresolved": sum(
                        bool(p.orientation and p.orientation.clockwise is None) for p in final.pages
                    ),
                }
            if body:
                bundle["body_route"] = body
            if route:
                bundle["template_route"] = route
            if split:
                bundle["split"] = split.model_dump(mode="json")
            digest = hashlib.sha256(
                json.dumps(bundle, sort_keys=True, ensure_ascii=False).encode()
            ).hexdigest()
            s.add(
                RevisionRow(
                    id=new_id("rev"),
                    tenant_id=job.tenant_id,
                    workspace_id=job.workspace_id,
                    document_id=job.document_id,
                    revision=number,
                    job_id=job.id,
                    ir=bundle,
                    ir_sha256=digest,
                )
            )
            s.flush()
            graph_store.build_initial(s, job.tenant_id, job.workspace_id, final, fields, "system:finalize")
            for r in ver["reviews"]:
                s.add(
                    ReviewItem(
                        id=new_id("rvw"),
                        tenant_id=job.tenant_id,
                        workspace_id=job.workspace_id,
                        job_id=job.id,
                        document_id=job.document_id,
                        revision=number,
                        atom_id=r["atom_id"],
                        reason_codes=r["reasons"],
                        number_index="current" if "OCR_SOURCE_CONFLICT" in r["reasons"] else None,
                        status=ReviewStatus.OPEN.value,
                        target=str(r["target"])[:240] if r.get("target") else None,
                    )
                )
            repo = Repo(s, lease.scope)
            # A corrected scan is paired with its own immutable, sensitive source.
            # Publish only that parent and only in the revision commit transaction.
            for page in final.pages:
                if page.deskew and page.deskew.recovery_artifact_id and not split:
                    view = repo.get(Artifact, page.deskew.recovery_artifact_id)
                    base = repo.get(Artifact, page.render_artifact_id) if page.render_artifact_id else None
                    if (
                        not view
                        or not base
                        or view.kind != "ocr_scan_variant"
                        or view.job_id != job.id
                        or base.job_id != job.id
                        or view.tombstoned_at
                        or view.purged_at
                        or base.tombstoned_at
                        or base.purged_at
                        or view.parent_artifact_id != base.id
                        or base.sha256 != page.render_sha256
                        or view.sha256 != page.deskew.ocr_sha256
                    ):
                        raise StageFailure("INVALID_HANDOFF", "unbound recovery variant")
                    view.visible = True
                if not page.deskew or not page.deskew.original_artifact_id or split:
                    continue
                parent = repo.get(Artifact, page.deskew.original_artifact_id)
                child = repo.get(Artifact, page.render_artifact_id) if page.render_artifact_id else None
                if (
                    not parent
                    or parent.kind != "render_original"
                    or parent.job_id != job.id
                    or parent.tombstoned_at
                    or parent.sha256 != page.deskew.original_sha256
                    or not child
                    or child.job_id != job.id
                    or child.parent_artifact_id != parent.id
                    or child.sha256 != page.render_sha256
                ):
                    raise StageFailure("INVALID_HANDOFF", "unbound original scan")
                parent.visible = True
            for art in s.execute(
                select(Artifact).where(Artifact.tenant_id == job.tenant_id, Artifact.id.in_(visible_ids))
            ).scalars():
                art.visible = True
            for ref, kinds in _ledger(s, job.id).items():
                if "reserve" in kinds:
                    settle(s, job, ref, kinds["reserve"])
            for p in s.execute(select(PageRow).where(PageRow.job_id == job.id)).scalars():
                if p.outcome is None:
                    p.outcome = PageOutcome.PARTIAL.value if partial else PageOutcome.OK.value
            job.result_revision = number
            set_job_status(s, job, JobStatus.PARTIAL if partial else JobStatus.SUCCEEDED)

        return StageOutput(NodeStatus.SUCCEEDED, {"committed": True}, hook)


COVERAGE_MIN_SIDE_PX = 6.0
ROI_PAD_MIN, ROI_PAD_MAX = 8, 64


def _conflict_reviews(rev: DocumentRevision, conflicts: set[str]) -> list[dict[str, Any]]:
    """Freeze all localized differences in bounded groups. A page-only ordering
    difference retains an anchor, without claiming that line is incorrect."""
    candidates = {c.candidate_id: c for c in rev.candidates if c.granularity == "line" and c.text.strip()}
    engines: dict[int, set[str]] = {}
    for c in candidates.values():
        engines.setdefault(c.page_index, set()).add(c.engine_id)
    reviews: list[dict[str, Any]] = []
    for page in rev.pages:
        if f"page_text:{page.page_index}" not in conflicts:
            continue
        lines = sorted(
            (a for a in page.atoms if a.kind == "line"), key=lambda a: (a.reading_order, a.atom_id)
        )
        different: list[str] = []
        occurrences = Counter(k for a in lines for k in set(a.candidate_ids))
        digit_lines: set[str] = set()
        overlaps = {a.atom_id: a.attributes["ocr_overlap"] for a in lines if a.attributes.get("ocr_overlap")}
        for a in lines:
            refs = [
                candidates[k]
                for k in a.candidate_ids
                if k in candidates and candidates[k].page_index == page.page_index
            ]
            values = {unicodedata.normalize("NFC", c.text.strip()) for c in refs}
            if len(values) > 1 or (refs and {c.engine_id for c in refs} != engines.get(page.page_index)):
                different.append(a.atom_id)
                if number_differences(
                    [(c.engine_id, c.text) for c in refs if occurrences[c.candidate_id] == 1]
                ):
                    digit_lines.add(a.atom_id)
        target = f"page:{page.page_index}"
        if not different:
            reviews.append(
                {
                    "target": target,
                    "atom_id": lines[0].atom_id if lines else None,
                    "reasons": ["OCR_SOURCE_CONFLICT", "OCR_PAGE_COMPARISON"],
                }
            )
            continue
        groups = [different[i : i + SOURCE_GROUP_SIZE] for i in range(0, len(different), SOURCE_GROUP_SIZE)]
        for position, group in enumerate(groups, 1):
            reasons = ["OCR_SOURCE_CONFLICT"]
            if len(groups) > 1:
                reasons.append(f"OCR_REVIEW_GROUP:{position}/{len(groups)}")
            if digit_lines.intersection(group):
                reasons.append("OCR_NUMBER_CONFLICT")
            issues = {overlaps.get(key) for key in group}
            if "number" in issues:
                reasons.append("OCR_OVERLAPPING_NUMBER")
            elif "text" in issues:
                reasons.append("OCR_OVERLAPPING_ROW")
            reviews.append({"target": target, "atom_id": group[0], "source_atoms": group, "reasons": reasons})
    return reviews


def _page_joins(
    plan_revision: int,
    inspect: dict[str, Any],
    render: dict[str, Any],
    recog: dict[str, Any],
    rev: DocumentRevision,
) -> tuple[list[JoinReport], ReadGaps]:
    """FR-38.3: the expected page set is frozen from the committed inspect manifest, never from the
    number of pages that produced results."""
    pages = {p["index"]: p for p in render["pages"]}
    required = tuple(f"physical_page:{i}" for i in range(int(inspect["page_count"])))
    digests = tuple(
        (f"physical_page:{i}", str(p["sha256"])) for i, p in sorted(pages.items()) if not p.get("failed")
    )
    page_results: list[BranchResult] = []
    for pg in rev.pages:
        rp = pages.get(pg.page_index, {})
        if pg.outcome in (PageOutcome.OK, PageOutcome.PARTIAL):
            has_text = any(a.is_text_unit for a in pg.atoms)
            status: Any = "ok" if has_text or rp.get("content_class") != "blank" else "blank"
        else:
            status = "failed"
        page_results.append(
            BranchResult(
                f"page:{pg.page_index}",
                f"physical_page:{pg.page_index}",
                status,
                0.0,
                input_digest=pg.render_sha256,
                order=(pg.page_index, 0),
            )
        )
    # Compare complete line sequences, excluding child words and preserving digits and punctuation.
    # Only equality matters. Neither the transcript nor its fingerprint enters the join report.
    lines: dict[tuple[int, str], list[str]] = {}
    for candidate in rev.candidates:
        if candidate.granularity == "line" and candidate.text.strip():
            key = (candidate.page_index, candidate.engine_id)
            lines.setdefault(key, []).append(unicodedata.normalize("NFC", candidate.text.strip()))
    evidence: list[BranchResult] = []
    for pidx, engines in recog["engines"].items():
        for eid, v in engines.items():
            transcript = lines.get((int(pidx), eid))
            evidence.append(
                BranchResult(
                    f"{eid}:{pidx}",
                    f"page_text:{pidx}",
                    "ok" if v.get("status") == "ok" else "failed",
                    0.0,
                    lineage=v.get("lineage"),
                    value=hashlib.sha256(json.dumps(transcript).encode()).hexdigest() if transcript else None,
                    order=(int(pidx), 0),
                )
            )
    text_targets = tuple(f"page_text:{i}" for i in range(int(inspect["page_count"])))
    joins = [
        settle_join(JoinSpec(plan_revision, "all_required", required, input_digests=digests), page_results),
        settle_join(JoinSpec(plan_revision, "independent_evidence", (), text_targets), evidence),
    ]
    return joins, _read_gaps(recog, joins[0].missing, set(lines))


def _read_gaps(recog: dict[str, Any], missing: list[str], transcripts: set[tuple[int, str]]) -> ReadGaps:
    """One cause per affected page, independent of agreement among the surviving readers.
    Use merged outcomes so a successful successor resolves its own previous failure.
    """
    gaps: ReadGaps = {target.removeprefix("physical_page:"): "page_missing" for target in missing}
    for page in recog["engines"].keys() | recog["routes"].keys():
        if page in gaps:
            continue
        engines = recog["engines"].get(page, {})
        route = recog["routes"].get(page, {})
        skipped = {
            row["engine"]: row["reason"] for row in route.get("rejected", []) if row["engine"] not in engines
        }
        if any(entry["status"] == "failed" for entry in engines.values()):
            gaps[page] = "reader_failed"
        elif skipped.get("E02") == "outside_input_scope" and "E02:scope_inactive" in route.get("notes", []):
            gaps[page] = "scope_inactive"
        elif any(
            reason.partition(":")[0] in {"budget", "health", "missing_capability"}
            for reason in skipped.values()
        ):
            gaps[page] = "reader_unavailable"
        elif len(engines) > 1 and 0 < sum((int(page), eid) in transcripts for eid in engines) < len(engines):
            gaps[page] = "empty_peer"
    return gaps


def _reason_code(error: str | None) -> str | None:
    """Transport errors carry exception text (possibly hosts); only the code is persisted."""
    if error is None:
        return None
    return "TRANSPORT_ERROR" if error.startswith("TRANSPORT_ERROR") else error


IMAGE_KINDS = frozenset({"render"})
TEXT_ALIGN_VERSION = "text_align@1"
REPLANNABLE_ERRORS = frozenset(c.value for c in TRANSIENT)
SUCCESSOR_DELAY_S = 0.2


def _language_options(opts: dict[str, Any], page: dict[str, Any]) -> dict[str, Any]:
    override = opts.get("page_languages", {}).get(str(page["index"]))
    if override is not None:
        if not local_cpu_engines(opts["engines"]) or override not in ("chi_sim", "eng", "chi_sim+eng"):
            raise StageFailure("INVALID_HANDOFF", "invalid language override")
        return {**opts, "languages": override}
    if not opts.get("script_policy"):
        return opts
    if (
        opts.get("script_policy") != SCRIPT_METHOD
        or not local_cpu_engines(opts["engines"])
        or opts["languages"] != "chi_sim"
    ):
        raise StageFailure("INVALID_HANDOFF", "invalid language route")
    try:
        script = ScriptReport.model_validate(page.get("script"))
    except ValueError as exc:
        raise StageFailure("INVALID_HANDOFF", "invalid script report") from exc
    return {**opts, "languages": script.language}


def _original_crop_fits(page: dict[str, Any], crop: tuple[int, int, int, int], max_pixels: int) -> bool:
    """Both broker preflight and the renderer must agree on the 200 to 400 DPI envelope."""
    x0, y0, x1, y1 = crop
    return (
        0 <= x0 < x1 <= page["width_px"]
        and 0 <= y0 < y1 <= page["height_px"]
        and 4 * (x1 - x0) * (y1 - y0) <= min(max_pixels, 4_500_000)
        and page["dpi"] == 200
    )


def _uses_original_crop(opts: dict[str, Any], engine: str, page: dict[str, Any], act: RepairAction) -> bool:
    if engine == "E10":
        return bool(
            opts.get("high_res_roi")
            and page.get("pdf_points")
            and page.get("dpi") == 200
            and act.policy_version in mobile_band.POLICIES
            and act.params == {"engine": "E10"}
        )
    return bool(
        opts.get("high_res_roi")
        and engine == "E09"
        and page.get("pdf_points")
        and (
            act.params.get("layout") == "amount"
            or act.params.get("variant") == "CV22"
            or act.policy_version in ("contract-format-v1", "contract-amount-v1")
        )
    )


def _scoped_pages(data: dict[str, Any], scope: dict[int, tuple[set[str], int]]) -> dict[str, Any]:
    return {**data, "pages": [p for p in data["pages"] if p["index"] in scope]}


def _check_retry_result(delta: Delta, parent: dict[str, Any], result: dict[str, Any]) -> None:
    allowed = {(str(t.page_index), t.engine) for t in delta.retry_targets}
    pages = {p for p, _ in allowed}
    if set(result["routes"]) != pages or not result["engines"].keys() <= pages:
        raise StageFailure("INVALID_HANDOFF", "retry page mismatch")
    for page, route in result["routes"].items():
        entries = result["engines"].get(page, {})
        selected = route["selected"]
        prior = parent["routes"][page]["calls_after"]
        if (
            str(route["page_index"]) != page
            or route["calls_before"] != prior
            or route["calls_after"] != prior + len(selected)
            or len(set(selected)) != len(selected)
            or [e for wave in route.get("waves", []) for e in wave] != selected
            or any((page, e) not in allowed or e not in entries for e in selected)
            or any((page, r["engine"]) not in allowed for r in route["rejected"])
            or any(
                (page, e) not in allowed
                or entry["engine"] != e
                or (entry["status"] == "ok" and e not in selected)
                for e, entry in entries.items()
            )
        ):
            raise StageFailure("INVALID_HANDOFF", "retry result outside pinned target")


def _retry_delta(
    revision: int, item_id: str, summary: dict[str, dict[str, Any]], render: dict[str, Any]
) -> Delta | None:
    """Freeze only attempted, transient failures on pages without any usable result."""
    targets = tuple(
        sorted(
            RetryTarget(int(i), eid, entry["error"])
            for i, pg in summary.items()
            if not any(e.get("status") == "ok" for e in pg.values())
            for eid, entry in pg.items()
            if entry.get("status") == "failed"
            and entry.get("invocation_id")
            and entry.get("error") in REPLANNABLE_ERRORS
        )
    )
    if not targets:
        return None
    shas = {p["index"]: p["sha256"] for p in render["pages"] if not p.get("failed")}
    pages = sorted({t.page_index for t in targets})
    if not set(pages) <= shas.keys():
        raise StageFailure("INVALID_HANDOFF", "retry page unavailable")
    inputs = [[t.page_index, shas[t.page_index], t.engine, t.reason] for t in targets]
    fp = hashlib.sha256(json.dumps(inputs).encode()).hexdigest()
    return Delta(
        revision,
        item_id,
        "pages:" + ",".join(map(str, pages)),
        "recognize",
        fp,
        TOOL_COST["ocr.recognize"] * len(targets),
        "PAGE_UNRECOGNIZED_TRANSIENT",
        ("recognize",),
        targets,
    )


def _merge_successor(base: dict[str, Any], node_id: str, extra: dict[str, Any]) -> dict[str, Any]:
    """Overlay a successor's per-page engine outcomes on the base result. A recorded failure is kept under
    ``superseded`` when the successor read the page; nothing the base node produced is discarded."""
    engines = {k: dict(v) for k, v in base.get("engines", {}).items()}
    routes = dict(base.get("routes", {}))
    for page, entries in extra.get("engines", {}).items():
        cur = engines.setdefault(page, {})
        for eid, e in entries.items():
            old = cur.get(eid)
            if old is None or (e.get("status") == "ok" and old.get("status") != "ok"):
                cur[eid] = {**e, "via": node_id, **({"superseded": old} if old else {})}
        if page in extra.get("routes", {}) and any(e.get("status") == "ok" for e in entries.values()):
            routes[page] = extra["routes"][page]
    successors = [
        *base.get("successors", []),
        {"node_id": node_id, "pages": sorted(extra.get("engines", {}))},
    ]
    return {**base, "engines": engines, "routes": routes, "successors": successors}


def _checkpoint_json(cp: Checkpoint) -> dict[str, Any]:
    def enc(e: WorkEntry) -> list[Any]:
        return [e.entry_id, e.kind, e.ref, e.digest, e.size, e.seq]

    return {
        "version": cp.version,
        "byte_budget": cp.byte_budget,
        "kept": [enc(e) for e in cp.kept],
        "pointers": [enc(e) for e in cp.pointers],
        "digest": cp.digest,
    }


def _checkpoint_from_json(d: dict[str, Any]) -> Checkpoint:
    def dec(v: list[Any]) -> WorkEntry:
        return WorkEntry(str(v[0]), str(v[1]), str(v[2]), str(v[3]), int(v[4]), int(v[5]))

    return Checkpoint([dec(v) for v in d["kept"]], [dec(v) for v in d["pointers"]], int(d["byte_budget"]))


def _rehydratable(ref: str) -> bool:
    kind, _, rid = ref.partition(":")
    return kind in ("toolcall", "handoff") or rid.startswith("art_")


def _wire_digest(input_sha: str, params: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps([input_sha, params], sort_keys=True).encode()).hexdigest()


def _engine_result_json(
    res: EngineResult,
    raw_artifact_id: str,
    page_index: int,
    roi: list[int] | None,
    variant: str = "none",
    projection: dict[str, Any] | None = None,
    *,
    raster: RasterInput | None,
    invocation_id: str,
    input_id: str,
    manifest_id: str | None,
) -> bytes:
    assert raster is not None and manifest_id is not None
    body = {
        "input_manifest_id": manifest_id,
        "raster": raster.model_dump(mode="json"),
        "invocation_id": invocation_id,
        "input_artifact_id": input_id,
        "page_index": page_index,
        "roi": roi,
        "request_variant": variant,
        "engine_id": res.engine_id,
        "engine_version": res.engine_version,
        "raw_artifact_id": raw_artifact_id,
        "raw_media_type": res.raw_media_type,
        "scope": res.scope,
        "model": res.model,
        "backend": res.backend,
        "lineage": res.lineage,
        "input_variant": res.input_variant,
        **({"coordinate_mapping": projection} if projection is not None else {}),
        **(
            {"visual_regions": [v.model_dump(mode="json") for v in res.visual_regions]}
            if res.visual_regions
            else {}
        ),
        "observations": [
            {
                "granularity": o.granularity,
                "text": o.text,
                "polygon": o.polygon,
                "native_scores": o.native_scores,
                "parent_index": o.parent_index,
                **({"cell_position": o.cell_position} if o.cell_position else {}),
            }
            for o in res.observations
        ],
    }
    return json.dumps(body, ensure_ascii=False, sort_keys=True).encode()


def _mark_column_fragments(
    rev: DocumentRevision,
    columns: Sequence[tuple[int, str, tuple[int, int, int, int], str]],
    accepted: Sequence[dict[str, Any]],
) -> DocumentRevision:
    """Line atoms inside an accepted vertical-stack column that do not carry its read are the line
    engine's one-glyph fragments of it (often segments of a row read across the table rules, so they
    cannot be superseded as whole candidates). They stay in the revision, marked ``superseded_by``."""
    reads = {
        c["data"]["candidate_id"]: c["data"]["attempt_id"]
        for c in accepted
        if c["data"]["attempt_id"] in {att for _, _, _, att in columns}
    }
    engines = {c.candidate_id: c.engine_id for c in rev.candidates}
    pages = []
    for page in rev.pages:
        mine = [(engine, crop, att) for pi, engine, crop, att in columns if pi == page.page_index]
        atoms = []
        for a in page.atoms:
            if a.kind == "line" and a.polygon and not any(cid in reads for cid in a.candidate_ids):
                box = _bbox(a.polygon)
                sources = {engines.get(cid) for cid in a.candidate_ids}
                hit = next(
                    (
                        att
                        for engine, crop, att in mine
                        if sources == {engine} and _box_inside(box, crop, 4.0)
                    ),
                    None,
                )
                if hit is not None:
                    a = a.model_copy(update={"attributes": {**a.attributes, "superseded_by": hit}})
            atoms.append(a)
        pages.append(page.model_copy(update={"atoms": atoms}))
    return rev.model_copy(update={"pages": pages})


def _table_candidates(
    candidates: list[dict[str, Any]], region: tuple[float, float, float, float]
) -> list[dict[str, Any]]:
    """Require a whole localized line in the diagnosed table and keep its children together.
    Rejected context stays in the attempt ledger, outside the active transcription."""
    lines = set()
    outside_parents = set()
    for candidate in candidates:
        data = candidate["data"]
        if not data.get("polygon"):
            continue
        box = _bbox(data["polygon"])
        inside = _box_inside(box, region, TOLERANCE_PX)
        if data["granularity"] == "line" and inside:
            lines.add(data["candidate_id"])
        elif not inside and candidate.get("parent"):
            outside_parents.add(candidate["parent"])
    lines.difference_update(outside_parents)
    return [c for c in candidates if c["data"]["candidate_id"] in lines or c.get("parent") in lines]


def _clip_roi(region: tuple[float, float, float, float] | None, w: int, h: int) -> tuple[int, int, int, int]:
    """A region already sized by its diagnoser, clipped to the page."""
    if region is None:
        return 0, 0, w, h
    x0, y0, x1, y1 = region
    return max(0, int(x0)), max(0, int(y0)), min(w, int(x1 + 0.999)), min(h, int(y1 + 0.999))


def _extend_row_start(
    crop: tuple[int, int, int, int], region: tuple[float, float, float, float], gap: list[float]
) -> tuple[int, int, int, int]:
    """Keep leading glyphs on an enlarged reread of a row obscured by a tall detection.

    A diagonal watermark may span several rows and hide the label to the left of a
    missing word. Add at most two glyph heights to the second crop only. Coverage and
    replacement remain scoped to the diagnosed gap and protected row.
    """
    height = gap[3] - gap[1]
    left, top, right, bottom = crop
    if not 4 <= height <= 160 or region[3] - region[1] < 3 * height or region[2] - region[0] < 10 * height:
        return crop
    return max(0, left - min(ROI_PAD_MAX, round(2 * height))), top, right, bottom


def _pad_roi(region: tuple[float, float, float, float] | None, w: int, h: int) -> tuple[int, int, int, int]:
    """Context padding proportional to the region height, bounded, clipped to the page."""
    if region is None:
        return 0, 0, w, h
    x0, y0, x1, y1 = region
    pad = int(min(ROI_PAD_MAX, max(ROI_PAD_MIN, 0.5 * (y1 - y0))))
    return (
        max(0, int(x0) - pad),
        max(0, int(y0) - pad),
        min(w, int(x1 + 0.999) + pad),
        min(h, int(y1 + 0.999) + pad),
    )


def _spacing_version(engine: str, opts: dict[str, Any], layout: str = "page") -> str | None:
    if latin_spacing(engine, opts["languages"], layout):
        return LATIN_SPACING_VERSION
    return SPACING_VERSION if _contract_spacing(engine, opts) else None


def _contract_spacing(engine: str, opts: dict[str, Any]) -> bool:
    pin = opts.get("schema") or {}
    return (
        engine == "E09"
        and opts["languages"] == "chi_sim"
        and pin.get("source") == "template"
        and pin.get("name") == "purchase_contract"
    )


def _repair_record(d: Diagnosis, act: RepairAction, status: str, reason: str | None) -> dict[str, Any]:
    return {
        "attempt_id": new_id("rpa"),
        **({"regional_engine": "E10"} if d.evidence.get("mobile_pdf400") else {}),
        "diagnosis_id": d.diagnosis_id,
        "diagnosis_kind": d.kind,
        "page_index": d.page_index,
        "action": act.kind,
        "params": act.params,
        "expected_cost": act.expected_cost,
        "policy_version": act.policy_version,
        "status": status,
        "reason": reason,
        "actor": "machine",
    }


def _limited_diagnoses(records: list[dict[str, Any]], resolved: set[str]) -> dict[str, int] | None:
    causes = {
        "agent_call_limit_reached": "agent",
        "job_budget_exhausted": "job",
        "page_budget_exhausted": "page",
        "roi_rounds_exhausted": "region",
        "deadline": "deadline",
    }
    counts = dict.fromkeys(causes.values(), 0)
    counted = set()
    for row in records:
        key = row["diagnosis_id"]
        if key in counted or key in resolved or row["status"] != "skipped":
            continue
        if cause := causes.get(row.get("reason") or ""):
            counts[cause] += 1
            counted.add(key)
    return counts if counted else None


def _regional_stops(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Summarize a failed check once, without forwarding provider messages or OCR text."""
    stops = []
    seen = set()
    for record in records:
        kind = record.get("diagnosis_kind")
        if kind not in ("price_band", "date_band") or record["diagnosis_id"] in seen:
            continue
        seen.add(record["diagnosis_id"])
        if record["status"] == "proposed":
            continue
        reason = record.get("reason")
        if reason == "variant_skipped:ROI_PIXEL_LIMIT":
            code = "region_size"
        elif reason in {"region_size", "region_memory"}:
            code = reason
        elif reason in {"repair_off", "drift_contracted", "ENGINE_DISABLED"}:
            code = "region_disabled"
        elif reason in {
            "agent_call_limit_reached",
            "job_budget_exhausted",
            "page_budget_exhausted",
            "roi_rounds_exhausted",
            "deadline",
        }:
            code = "region_budget"
        elif reason in {"unknown_delivery_pending", "UNKNOWN_DELIVERY"}:
            code = "region_uncertain"
        else:
            code = "region_unavailable"
        stops.append(
            {
                "page_index": record["page_index"],
                "role": "amount" if kind == "price_band" else "sign_date",
                "reason": code,
                **({"engine": "E10"} if record.get("regional_engine") == "E10" else {}),
            }
        )
    return stops


def _repair_exit(
    diags: list[Diagnosis], resolved: set[str], human: set[str], records: list[dict[str, Any]]
) -> str:
    if not diags:
        return "no_diagnoses"
    if all(d.diagnosis_id in resolved for d in diags):
        return "evidence_sufficient"
    reasons = {r.get("reason") for r in records}
    if "deadline" in reasons:
        return "deadline"
    if "agent_call_limit_reached" in reasons:
        return "budget_exhausted"
    if reasons & {"job_budget_exhausted", "page_budget_exhausted", "roi_rounds_exhausted"} and not resolved:
        return "budget_exhausted"
    if human:
        return "human_review"
    if any(r["status"] in ("rejected", "failed") for r in records):
        return "no_improvement"
    return "unrecoverable"


def _merge_by_position(base: list[dict[str, Any]], extra: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Insert each new line candidate before the first same-engine, same-page line that starts below
    it; children follow their parent."""
    out = list(base)
    for c in extra:
        if c.get("granularity") != "line" or not c.get("polygon"):
            out.append(c)
            continue
        top = min(p[1] for p in c["polygon"])
        at = len(out)
        for i, o in enumerate(out):
            if (
                o["page_index"] == c["page_index"]
                and o["engine_id"] == c["engine_id"]
                and o.get("granularity") == "line"
                and o.get("polygon")
                and min(p[1] for p in o["polygon"]) > top
            ):
                at = i
                break
        out.insert(at, c)
    return out


def _iou(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return 0.0
    inter = w * h
    return inter / ((a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter)


def _box_inside(
    b: tuple[float, float, float, float], roi: tuple[float, float, float, float], slack: float
) -> bool:
    lo = b[0] >= roi[0] - slack and b[1] >= roi[1] - slack
    return lo and b[2] <= roi[2] + slack and b[3] <= roi[3] + slack


def _bbox(pts: Sequence[tuple[float, float]]) -> tuple[float, float, float, float]:
    xs, ys = [q[0] for q in pts], [q[1] for q in pts]
    return min(xs), min(ys), max(xs), max(ys)


def _verified_digit_box(
    atom: Atom, candidates: dict[str, Candidate]
) -> tuple[float, float, float, float] | None:
    """Use only the aligned optical footprint of a narrow, isolated PDF digit for ink coverage."""
    if (
        atom.kind != "line"
        or len(atom.text) != 1
        or atom.text not in "0123456789"
        or not atom.polygon
        or len(atom.candidate_ids) != 2
        or atom.attributes.get("superseded_by")
    ):
        return None
    native, other = (candidates.get(key) for key in atom.candidate_ids)
    if (
        not native
        or not other
        or native.engine_id != NATIVE_ENGINE
        or other.engine_id == NATIVE_ENGINE
        or native.polygon != atom.polygon
        or not other.polygon
        or any(
            c.text != atom.text or c.page_index != atom.page_index or c.granularity != "line"
            for c in (native, other)
        )
    ):
        return None
    x, y, r, b = _bbox(atom.polygon)
    h = b - y
    box = _bbox(other.polygon)
    left, top, right, bottom = box
    if not (
        0 < r - x <= 0.6 * h
        and left <= x < r <= right
        and top <= y < b <= bottom
        and right - left <= h
        and bottom - top <= 1.6 * h
        and abs(left + right - x - r) <= 0.3 * h
        and abs(top + bottom - y - b) <= 0.3 * h
    ):
        return None
    return box


def _bbox_poly(pts: list[tuple[float, float]]) -> list[tuple[float, float]]:
    xs, ys = [q[0] for q in pts], [q[1] for q in pts]
    return [(min(xs), min(ys)), (max(xs), min(ys)), (max(xs), max(ys)), (min(xs), max(ys))]


def _assemble_chunk(
    target: str,
    p: ExtractionProvider,
    ch: Chunk,
    schema: Any,
    focus: tuple[str, ...],
    revision: int,
    profile: Profile,
) -> Assembly:
    """FR-37.2: what a remote extractor may receive, sized against the profile's input cap after the
    completion reservation. The provider's own context window is UNVERIFIED, so the profile cap governs.
    Every unit is required; a table row and the repeated header band each travel as one group."""
    items = [
        EvidenceItem(
            u.atom_id,
            f"atom:{u.atom_id}@rev{revision}",
            u.render(handle, repeated=rep),
            group=(f"hdr:{u.table_id}" if rep else f"row:{u.table_id}:{u.row}") if u.table_id else None,
            required=True,
        )
        for handle, u, rep in ch.entries()
    ]
    control = [("system", SYSTEM_PROMPT), ("schema", schema_brief(schema, focus))]
    reserve = int(getattr(p, "max_tokens", 0) or 0)
    budget = Budget(
        profile.budgets.context_tokens - reserve - CONTEXT_SAFETY_TOKENS,
        max_request_bytes=int(getattr(p, "max_request_bytes", 0) or 256 * 1024),
    )
    return assemble(target, control, items, budget)


def _fusion_engines(opts: dict[str, Any], recog: dict[str, Any]) -> list[str]:
    native = any(NATIVE_ENGINE in pg for pg in recog["engines"].values())
    return [*opts["engines"], NATIVE_ENGINE] if native else list(opts["engines"])


def _sidecar(out: Path, reported: object, suffix: str) -> Path:
    """The worker is untrusted: only the exact sibling of its own output may be read back."""
    expected = Path(str(out) + suffix)
    if not isinstance(reported, str) or Path(reported) != expected or expected.is_symlink():
        raise StageFailure("SANDBOX_PROTOCOL_VIOLATION", f"unexpected sidecar path for {suffix}")
    return expected


# ---------------------------------------------------------------------- reconciliation


def _align_unlocalized(lines: list[Atom], boxed: list[Candidate], page_report: dict[str, Any]) -> list[Atom]:
    """FR-14.4 producer: a fused line whose chosen candidates carry no box is aligned by text to the boxed
    line candidates of one other source on the same page (text layer first, then engine order). A match
    sets ``aligned`` localization with the matched boxes; an equally good alternative leaves the line
    unlocalized with every alternative recorded; nothing is guessed from position."""
    todo = [i for i, a in enumerate(lines) if a.polygon is None and a.text.strip()]
    if not todo or not boxed:
        return lines
    by_source: dict[str, list[Candidate]] = {}
    for c in boxed:
        by_source.setdefault(c.engine_id, []).append(c)
    source = max(sorted(by_source), key=lambda e: (e == NATIVE_ENGINE, len(by_source[e])))
    ordered = sorted(
        by_source[source],
        key=lambda c: (min(y for _, y in c.polygon or [(0, 0)]), min(x for x, _ in c.polygon or [(0, 0)])),
    )
    boxes = [DetBox(c.candidate_id, list(c.polygon or []), c.text, k) for k, c in enumerate(ordered)]
    try:
        result = align([lines[i].text for i in todo], boxes)
    except ValueError as exc:
        page_report["text_alignment"] = {"source": source, "skipped": str(exc)[:120]}
        return lines
    out = list(lines)
    stats = {"aligned": 0, "ambiguous": 0, "unmatched": 0}
    for i, al in zip(todo, result, strict=True):
        stats[al.status] += 1
        attrs = dict(out[i].attributes)
        attrs |= {
            "alignment_method": TEXT_ALIGN_VERSION,
            "alignment_source": source,
            "alignment_status": al.status,
            "alignment_box_ids": ",".join(al.box_ids) or None,
            "alignment_score": round(al.score, 4),
            "alignment_alternatives": "|".join(",".join(a) for a in al.alternatives) or None,
        }
        if al.status == "aligned" and al.polygon:
            out[i] = out[i].model_copy(
                update={"polygon": al.polygon, "localization": "aligned", "attributes": attrs}
            )
        else:
            out[i] = out[i].model_copy(update={"attributes": attrs})
    page_report["text_alignment"] = {"source": source, **stats}
    return out


CHECKBOX_GLYPHS = frozenset("☐☑☒□■▢▣✓✔✗✘")


def _checkbox_atoms(
    page_index: int, controls: list[dict[str, Any]], lines: list[Atom]
) -> tuple[list[Atom], list[dict[str, Any]]]:
    """FR-14.8 producer: CV42 checkboxes become their own atoms with state from the measured fill; the
    label is the line whose box holds the label ink's centre, else none. A box inside a recognised text
    line is a glyph (e.g. the enclosed frame of 囗-radical characters) unless that line reads a checkbox
    symbol; such boxes are reported, not emitted."""
    out: list[Atom] = []
    dropped: list[dict[str, Any]] = []
    for k, c in enumerate(controls):
        bx0, by0, bx1, by1 = c["box"]
        mx, my = (bx0 + bx1) / 2, (by0 + by1) / 2
        host = next(
            (
                a
                for a in lines
                if a.polygon
                and _bbox_of(a.polygon)[0] <= mx <= _bbox_of(a.polygon)[2]
                and _bbox_of(a.polygon)[1] <= my <= _bbox_of(a.polygon)[3]
            ),
            None,
        )
        if host is not None and not (CHECKBOX_GLYPHS & set(host.text)):
            dropped.append({"box": c["box"], "reason": "inside_text_line", "line": host.atom_id})
            continue
        label = None
        if c.get("label_box"):
            x0, y0, x1, y1 = c["label_box"]
            cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
            for a in lines:
                if a.polygon:
                    b = _bbox_of(a.polygon)
                    if b[0] <= cx <= b[2] and b[1] <= cy <= b[3]:
                        label = a.atom_id
                        break
        x0, y0, x1, y1 = c["box"]
        atom = checkbox_atom(
            page_index, f"p{page_index}-cb{k}", (x0, y0, x1, y1), c.get("fill"), label, "estimated"
        )
        out.append(atom.model_copy(update={"attributes": {**atom.attributes, "detector": "CV42"}}))
    return out, dropped


def _valid_box(b: object, w: int, h: int) -> bool:
    return (
        isinstance(b, list)
        and len(b) == 4
        and all(isinstance(v, int) for v in b)
        and 0 <= b[0] < b[2] <= w
        and 0 <= b[1] < b[3] <= h
    )


def _bbox_of(poly: Sequence[tuple[float, float]]) -> tuple[float, float, float, float]:
    xs, ys = [p[0] for p in poly], [p[1] for p in poly]
    return min(xs), min(ys), max(xs), max(ys)


def _weak_word(word: Candidate, threshold: int = 40) -> bool:
    """A review hint only. Never use native word scores as probabilities or votes."""
    if word.engine_id != "E09" or word.granularity != "word" or len(word.native_scores) != 1:
        return False
    score = word.native_scores[0]
    return (
        score.engine_id == word.engine_id
        and score.name == "tesseract_word_conf"
        and score.scale == "tesseract_conf_0_100"
        and 0 <= score.value < threshold
    )


def reconcile(
    document_id: str,
    render: dict[str, Any],
    recog: dict[str, Any],
    cands: list[dict[str, Any]],
    engines: list[str],
    inspect: dict[str, Any] | None = None,
    mode: str = "balanced",
    report: list[dict[str, Any]] | None = None,
    superseded: frozenset[str] = frozenset(),
    controls: dict[int, list[dict[str, Any]]] | None = None,
    native_groups: dict[int, list[list[str]]] | None = None,
) -> DocumentRevision:
    """Per page, line candidates of every successful engine are aligned and arbitrated (FR-06); whole
    lines are selected and all candidates stay attached. ``compare`` mode keeps engines apart and
    selects nothing beyond the first engine's lines. Nothing is auto-accepted without calibration."""
    report = report if report is not None else []
    meta = {p["index"]: p for p in (inspect or {}).get("pages", [])}

    def page_meta(idx: int, rp: dict[str, Any]) -> dict[str, Any]:
        m = meta.get(idx, {})
        return {
            "printed_label": m.get("printed_label"),
            "page_class": m.get("page_class"),
            "content_class": rp.get("content_class"),
            "page_to_px": rp.get("page_to_px"),
            "applied_turn": rp.get("applied_turn", 0),
            "orientation": rp.get("orientation"),
            "deskew": rp.get("deskew"),
        }

    pages: list[PageIR] = []
    text_parts: list[str] = []
    offset = 0
    all_cands = [
        Candidate.model_validate({k: v for k, v in c.items() if k != "parent_candidate_id"}) for c in cands
    ]
    # Build once per document. Preserve physical observation order even for
    # split/merged lines whose children arrived interleaved.
    by_id = {c.candidate_id: c for c in all_cands}
    lines_by_source: dict[tuple[int, str], list[Candidate]] = {}
    boxed_by_page: dict[int, list[Candidate]] = {}
    children: dict[str, list[int]] = {}
    for pos, candidate in enumerate(all_cands):
        if candidate.candidate_id not in superseded and (
            candidate.granularity == "line"
            or (
                candidate.granularity == "block"
                and candidate.engine_id == "E01"
                and (candidate.engine_version or "").startswith("4.4.6/basic-onnx/")
            )
        ):
            lines_by_source.setdefault((candidate.page_index, candidate.engine_id), []).append(candidate)
            if candidate.granularity == "line" and candidate.polygon:
                boxed_by_page.setdefault(candidate.page_index, []).append(candidate)
        parent = cands[pos].get("parent_candidate_id")
        if parent and candidate.granularity == "word":
            source = by_id.get(parent)
            if source and (source.page_index, source.engine_id, source.attempt_id) == (
                candidate.page_index,
                candidate.engine_id,
                candidate.attempt_id,
            ):
                children.setdefault(parent, []).append(pos)
                if (
                    source.granularity == "line"
                    and source.raw_artifact_id
                    and source.raw_artifact_id == candidate.raw_artifact_id
                ):
                    all_cands[pos] = candidate.model_copy(update={"parent_candidate_id": parent})
    for p in render["pages"]:
        idx = p["index"]
        scan_method = ((p.get("deskew") or {}).get("recovery") or {}).get("method")
        if p.get("failed"):
            pages.append(
                PageIR(
                    page_index=idx,
                    width_px=None,
                    height_px=None,
                    render_dpi=None,
                    render_artifact_id=None,
                    render_sha256=None,
                    outcome=PageOutcome.FAILED,
                    failure_reason=p["reason"],
                    **page_meta(idx, p),
                )
            )
            continue
        status = recog["engines"].get(str(idx), {})
        ok_engines = [e for e in engines if status.get(e, {}).get("status") == "ok"]
        atoms: list[Atom] = []
        outcome = PageOutcome.OK if ok_engines else PageOutcome.FAILED
        if ok_engines:
            lineage = {e: status[e].get("lineage") for e in ok_engines}
            # Basic returns paragraphs with block-level bounds. Table parents already
            # contribute through structured cells and must not enter the text stream twice.
            tables = {cell[0] for engine in ok_engines for cell in status[engine].get("table_cells", [])}
            by_engine = {
                e: [
                    Member(
                        c.candidate_id,
                        e,
                        lineage[e],
                        c.text,
                        c.polygon,
                        i,
                        native=c.localization == "native",
                        evidence=row_evidence(c, [all_cands[k] for k in children[c.candidate_id]])
                        if mode != "compare"
                        and e == "E09"
                        and lineage[e] == "tesseract"
                        and lineage.get("E10") == "ppocrv5-mobile"
                        and c.candidate_id in children
                        and len(children[c.candidate_id]) <= 128
                        else None,
                    )
                    for i, c in enumerate(
                        x
                        for x in lines_by_source.get((idx, e), [])
                        if x.granularity == "line" or x.candidate_id not in tables or len(ok_engines) == 1
                    )
                ]
                for e in ok_engines
            }
            regions = (
                align_page(idx, by_engine)
                if mode != "compare"
                else align_page(idx, {ok_engines[0]: by_engine[ok_engines[0]]})
            )
            if mode != "compare" and len(ok_engines) == 2:
                measured: dict[str, list[tuple[str, list[tuple[float, float]]]]] = {}
                for members in by_engine.values():
                    for member in members:
                        parent = member.candidate_id
                        for child in children.get(parent, []):
                            word = all_cands[child]
                            if word.localization == "native" and word.polygon:
                                measured.setdefault(parent, []).append((word.text, word.polygon))
                regions = attach_spanning_words(regions, measured)
            column_groups = (native_groups or {}).get(idx, [])
            regions = combine_native_columns(regions, column_groups)
            trusted_native = (
                NATIVE_ENGINE
                if meta.get(idx, {}).get("text_layer_trust") == "trusted"
                and lineage.get(NATIVE_ENGINE) == NATIVE_LINEAGE
                else None
            )
            decisions = [arbitrate(r, trusted_native=trusted_native) for r in regions]
            report.append(
                {
                    "page_index": idx,
                    "engines": ok_engines,
                    "decisions": [d.to_json() for d in decisions],
                    "native_vertical_groups": column_groups,
                    "native_vertical_policy": "native-ruled-column-v1",
                }
            )
            first_part = len(text_parts)
            block_id = f"p{idx}-b0"
            block_start = offset
            alerts = set(status.get("E09", {}).get("amount_digit_alerts", []))
            line_atoms: list[Atom] = []
            word_atoms: list[Atom] = []
            for region, d in zip(regions, decisions, strict=True):
                if d.text is None or d.status in (QualityDisposition.MISSING, QualityDisposition.UNREADABLE):
                    continue
                li = len(line_atoms)
                start = offset
                text_parts.append(d.text)
                offset += len(d.text)
                line_id = f"p{idx}-l{li}"
                chosen = [by_id[c] for c in d.chosen]
                polys = [pt for c in chosen if c.polygon for pt in c.polygon]
                poly = _bbox_poly(polys) if polys and all(c.polygon for c in chosen) else None
                if len(chosen) == 1:
                    poly = chosen[0].polygon
                others = [m.candidate_id for m in region.members if m.candidate_id not in d.chosen]
                paragraph = any(c.granularity == "block" for c in chosen)
                line_atoms.append(
                    Atom(
                        atom_id=line_id,
                        parent_id=None if paragraph else block_id,
                        page_index=idx,
                        kind="block" if paragraph else "line",
                        reading_order=li,
                        text=d.text,
                        text_span=(start, offset),
                        polygon=poly,
                        localization=(
                            "native"
                            if "vertical_native" not in region.flags
                            and all(c.localization == "native" for c in chosen)
                            else "aligned"
                        )
                        if poly
                        else "unavailable",
                        granularity="block" if paragraph else "line",
                        candidate_ids=list(d.chosen) + others,
                        attributes=(
                            {"table_stream": True}
                            if paragraph and chosen[0].candidate_id in tables
                            else {"text_unit": True}
                            if paragraph
                            else {"amount_digit_alert": True}
                            if alerts.intersection(d.chosen)
                            else {"amount_prefix_alert": True}
                            if len(chosen) == 1 and chosen[0].engine_id == "E09" and ambiguous_prefix(d.text)
                            else {}
                        )
                        | (
                            {"ocr_overlap": "number" if "critical_disagreement" in d.reasons else "text"}
                            if "overlapping_row_conflict" in d.reasons
                            else {}
                        ),
                        disposition=d.status,
                    )
                )
                cursor = start
                chosen_ids = set() if paragraph else set(d.chosen)
                wi = 0
                for child in sorted(i for cid in chosen_ids for i in children.get(cid, [])):
                    w = all_cands[child]
                    pos = d.text.find(w.text, cursor - start)
                    if pos < 0:
                        continue
                    ws = start + pos
                    word_atoms.append(
                        Atom(
                            atom_id=f"{line_id}-w{wi}",
                            parent_id=line_id,
                            page_index=idx,
                            kind="word",
                            reading_order=wi,
                            text=w.text,
                            text_span=(ws, ws + len(w.text)),
                            polygon=w.polygon,
                            localization=w.localization,
                            granularity="word",
                            candidate_ids=[w.candidate_id],
                            attributes={"weak_word_v1": True}
                            if len(chosen) == 1 and chosen[0].engine_id == "E09" and _weak_word(w)
                            else {"weak_name_word_v2": True}
                            if scan_method == RECOVERY_METHOD
                            and len(chosen) == 1
                            and chosen[0].engine_id == "E09"
                            and _weak_word(w, 70)
                            else {},
                            disposition=d.status,
                        )
                    )
                    wi += 1
                    cursor = ws + len(w.text)
                text_parts.append("\n")
                offset += 1
            line_atoms = _align_unlocalized(line_atoms, boxed_by_page.get(idx, []), report[-1])
            polys = [pt for a in line_atoms if a.polygon for pt in a.polygon]
            block_poly = None
            if polys and all(a.polygon for a in line_atoms):
                block_poly = _bbox_poly(polys)
            block_text = "".join(text_parts[first_part:])
        if ok_engines and line_atoms:
            if any(a.kind == "line" for a in line_atoms):
                atoms.append(
                    Atom(
                        atom_id=block_id,
                        parent_id=None,
                        page_index=idx,
                        kind="block",
                        reading_order=0,
                        text=block_text,
                        text_span=(block_start, offset),
                        polygon=block_poly,
                        localization=(
                            "unavailable"
                            if not block_poly
                            else "aligned"
                            if any(a.localization == "aligned" for a in line_atoms)
                            else "native"
                        ),
                        granularity="block",
                        disposition=QualityDisposition.NEEDS_REVIEW,
                    )
                )
            atoms.extend(line_atoms)
            atoms.extend(word_atoms)
        for engine in ok_engines[:1] if mode == "compare" else ok_engines:
            for number, raw_region in enumerate(status[engine].get("visual_regions", [])):
                visual = VisualRegion.model_validate(raw_region)
                prefix = f"p{idx}-{engine}-visual-"
                atoms.append(
                    region_atom(
                        idx,
                        prefix + str(number),
                        visual.kind,
                        visual.box,
                        text=visual.seal_ocr or visual.text,
                        localization="native",
                        parent_id=prefix + str(visual.parent) if visual.parent is not None else None,
                        engine_id=engine,
                        visual_index=number,
                        **({"seal_ocr": True} if visual.seal_ocr else {}),
                        **({"chart": True} if visual.is_chart else {}),
                    )
                )
        if controls and controls.get(idx):
            cb, dropped = _checkbox_atoms(idx, controls[idx], [a for a in atoms if a.kind == "line"])
            atoms.extend(cb)
            if dropped and ok_engines:
                report[-1]["checkbox_rejected"] = dropped
        pages.append(
            PageIR(
                page_index=idx,
                width_px=p["width_px"],
                height_px=p["height_px"],
                render_dpi=p["dpi"],
                render_artifact_id=p["artifact_id"],
                render_sha256=p["sha256"],
                pdf_points=tuple(p["pdf_points"]) if p.get("pdf_points") else None,
                outcome=outcome,
                atoms=atoms,
                **page_meta(idx, p),
            )
        )
    return DocumentRevision(
        document_id=document_id,
        revision=1,
        source_sha256=render["source_sha256"],
        text_stream_id=f"{document_id}:text",
        text="".join(text_parts),
        pages=pages,
        candidates=all_cands,
    )
