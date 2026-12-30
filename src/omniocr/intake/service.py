"""Upload intake: validate, stage, dedupe by idempotency key, create job + pinned plan atomically."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any, BinaryIO

from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from omniocr.agent_runtime.planner import (
    compile_default_plan,
    compile_split_plan,
    config_snapshot,
    work_envelope,
)
from omniocr.agent_runtime.skill_releases import active_pins
from omniocr.config import Profile, check_disk_admission
from omniocr.domain.deskew import METHOD as DESKEW_METHOD
from omniocr.domain.first_read import is_custom_ocr, is_local_ocr_id
from omniocr.domain.ids import TenantScope, new_id
from omniocr.domain.scan_recovery import METHOD as RECOVERY_METHOD
from omniocr.domain.scan_recovery import METHODS as RECOVERY_METHODS
from omniocr.domain.script import METHOD as SCRIPT_METHOD
from omniocr.domain.script import LanguagePins, local_cpu_engines
from omniocr.domain.states import JobStatus
from omniocr.engines.registry import Registry
from omniocr.identity.service import authorize
from omniocr.identity.workspaces import Ceilings, active_jobs_in_workspace, effective_policy
from omniocr.intake.retention import document_live
from omniocr.intake.validate import MediaRejected, safe_filename, validate_media
from omniocr.operations import body_route, template_route
from omniocr.operations.page_turns import PageTurns
from omniocr.operations.splits import SplitPin, SplitRequest
from omniocr.pipeline.extraction import parse_specs
from omniocr.pipeline.queue import ACTIVE_JOB_STATES, emit, enqueue_nodes, now, tenant_lock
from omniocr.routing.modes import MODES
from omniocr.schema.compiler import SchemaError
from omniocr.schema.registry import RegistryError, SchemaRegistry
from omniocr.storage.artifacts import ArtifactStore
from omniocr.storage.db import Database
from omniocr.storage.models import Artifact, Document, Job, PlanRevisionRow, RevisionRow, Workspace
from omniocr.storage.repo import Repo
from omniocr.validation.rules import parse_rules


class IdempotencyConflict(RuntimeError):
    pass


class LocalOCRConflict(RuntimeError):
    """The requested source is no longer the current idle revision."""


class OptionsRejected(ValueError):
    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code


def upload_batch_id(scope: TenantScope, batch_key: str) -> str:
    if not re.fullmatch(r"[a-zA-Z0-9_-]{16,80}", batch_key):
        raise OptionsRejected("INVALID_BATCH_KEY", "expected an opaque upload group key")
    identity = [scope.tenant_id, scope.workspace_id, scope.principal_id, batch_key]
    return "batch_" + hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:32]


class QuotaExceeded(RuntimeError):
    """Admission refused by a hierarchical quota; stable code plus when retrying can succeed."""

    def __init__(self, code: str, detail: str, retry_after_s: int) -> None:
        super().__init__(detail)
        self.code = code
        self.retry_after_s = retry_after_s


@dataclass(frozen=True)
class SubmitResult:
    job_id: str
    document_id: str
    replayed: bool
    batch_id: str | None = None


_LANGS = re.compile(r"[a-z_]{2,16}(\+[a-z_]{2,16}){0,3}")
_SKILL_ID = re.compile(r"[a-z][a-z0-9_]{2,63}")
DEFAULT_OPTIONS: dict[str, Any] = {"dpi": 200, "languages": "chi_sim+eng", "fields": []}
EXTRACTORS = frozenset({"rules", "llm_fixture", "DS-CHAT"})
REMOTE_EXTRACTOR_TOOLS = {"DS-CHAT": "egress.deepseek"}


class IntakeService:
    def __init__(
        self,
        db: Database,
        store: ArtifactStore,
        profile: Profile,
        registry: Registry,
        var_dir: Path,
        *,
        mobile_glm_dpi: int | None = None,
        mineru_ready: Callable[[], bool] | None = None,
    ) -> None:
        self.db = db
        self.store = store
        self.profile = profile
        self.registry = registry
        self.var_dir = var_dir
        self.schemas = SchemaRegistry(db)
        self._mineru_ready = mineru_ready
        self.mobile_glm_dpi = mobile_glm_dpi

    def supports_page_pairs(self, engine: str) -> bool:
        limits = self.profile.concurrency
        return (
            engine in self.profile.engines
            and min(limits.global_, limits.cpu_pool) >= 2
            and (
                (self.profile.name == "cpu" and engine in {"E09", "E10"})
                or (self.profile.name == "mock" and engine == "FIXTURE")
            )
        )

    def _check_engine_memory(self, opts: dict[str, Any]) -> None:
        # Only the single local MinerU route requires this capacity. Check after
        # idempotency lookup so a lost response can still be recovered under load.
        if opts.get("engines") == ["E01"] and self._mineru_ready and not self._mineru_ready():
            raise QuotaExceeded("MINERU_MEMORY_PRESSURE", "insufficient memory for local MinerU", 30)

    def supports_scan(self, engines: list[str]) -> bool:
        """Allow a configured local reader or the Mobile and Tesseract CPU pair."""
        if self.profile.name != "cpu":
            return False
        if len(engines) != 1 and local_cpu_engines(engines):
            return all(self.supports_scan([eid]) for eid in engines)
        if len(engines) != 1:
            return False
        engine = engines[0]
        if not is_local_ocr_id(engine) or engine not in self.profile.engines:
            return False
        entry = self.registry.get(engine)
        return (
            entry.kind.value == ("local_http" if is_custom_ocr(engine) else "local_cli")
            and entry.dispatchable
        )

    def normalize_options(
        self, options: dict[str, Any] | None, scope: TenantScope | None = None
    ) -> dict[str, Any]:
        opts = {**DEFAULT_OPTIONS, **(options or {})}
        unknown = set(opts) - {
            "dpi",
            "languages",
            "fields",
            "engines",
            "mode",
            "rules",
            "schema",
            "auto_template",
            "body_rules",
            "extractors",
            "skills",
            "locale",
            "memory",
            "native_text",
            "high_res_roi",
            "page_turns",
            "page_languages",
            "page_parallelism",
            "auto_orient",
            "deskew",
            "scan_recovery",
            "scan_recovery_version",
            "repair",
        }
        if unknown:
            raise OptionsRejected("INVALID_OPTIONS", f"unknown options {sorted(unknown)}")
        engines = opts.get("engines", self.profile.engines[:1])
        if (
            not isinstance(engines, list)
            or not engines
            or not all(isinstance(e, str) and e for e in engines)
            or len(set(engines)) != len(engines)
        ):
            raise OptionsRejected("INVALID_OPTIONS", "engines must be a nonempty list of distinct engine IDs")
        engines = list(engines)
        for key in ("languages", "mode", "native_text", "repair"):
            if key in opts and (not isinstance(opts[key], str) or not opts[key]):
                raise OptionsRejected("INVALID_OPTIONS", f"{key} must be a nonempty string")
        for e in engines:
            if e not in self.profile.engines:
                raise OptionsRejected(
                    "ENGINE_NOT_IN_PROFILE", f"{e} not enabled in profile {self.profile.name}"
                )
            try:
                entry = self.registry.get(e)
            except KeyError as exc:
                raise OptionsRejected("ENGINE_UNKNOWN", e) from exc
            if not entry.dispatchable:
                raise OptionsRejected("ENGINE_NOT_DISPATCHABLE", f"{e} is {entry.status}")
        # Only the composition root can enable this pair. Do not treat an
        # authorized GLM as a CPU reader or let transforms invalidate its raster.
        mobile_glm = (
            engines == ["E10", "E02"]
            and self.profile.name == "authorized-existing"
            and self.mobile_glm_dpi is not None
        )
        if mobile_glm:
            if "dpi" not in (options or {}) or opts["dpi"] == "auto":
                opts["dpi"] = self.mobile_glm_dpi
            opts.setdefault("mode", "audit")
            opts.setdefault("native_text", "off")
            if opts["mode"] not in ("accurate", "audit") or opts["native_text"] != "off":
                raise OptionsRejected(
                    "INVALID_OPTIONS", "pinned Mobile + GLM requires audit or accurate raster OCR"
                )
        schema_request = opts.get("schema")
        template = schema_request.get("template") if isinstance(schema_request, dict) else None
        langs = str(opts["languages"])
        if langs == "auto":
            chinese_template = (
                "body_rules" in opts
                or opts.get("auto_template") is True
                or template
                in (
                    "purchase_contract",
                    "vat_invoice",
                    "purchase_receipt",
                )
            )
            langs = (
                "chi_sim"
                if (local_cpu_engines(engines) or mobile_glm) and chinese_template
                else DEFAULT_OPTIONS["languages"]
            )
        if "E10" in engines and (
            not (local_cpu_engines(engines) or mobile_glm)
            or langs not in {"chi_sim", "eng", "chi_sim+eng", "eng+chi_sim"}
        ):
            raise OptionsRejected(
                "INVALID_OPTIONS", "PP-OCRv5 Mobile requires a Chinese or English CPU route"
            )
        if not _LANGS.fullmatch(langs):
            raise OptionsRejected("INVALID_OPTIONS", "languages")
        # Only the paired Chinese CPU conditions benefit from this preset.
        # Freeze the actual number in the job, including on later replay.
        if opts["dpi"] == "auto":
            fine_print = opts.get("auto_template") is True or template == "purchase_receipt"
            dpi = (
                250
                if (
                    fine_print
                    and local_cpu_engines(engines)
                    and langs == "chi_sim"
                    and not opts.get("high_res_roi")
                )
                else 200
            )
        else:
            value = opts["dpi"]
            if isinstance(value, str) and re.fullmatch(r"[0-9]{2,3}", value):
                value = int(value)
            if type(value) is not int or not 72 <= value <= 400:
                raise OptionsRejected("INVALID_OPTIONS", "dpi must be auto or an integer within [72, 400]")
            dpi = value
        if mobile_glm and dpi != self.mobile_glm_dpi:
            raise OptionsRejected("INVALID_OPTIONS", "Mobile + GLM requires the pinned DPI")
        fields = opts["fields"]
        if not isinstance(fields, list) or not all(isinstance(f, dict) for f in fields) or len(fields) > 50:
            raise OptionsRejected("INVALID_OPTIONS", "fields must be a list of at most 50 objects")
        try:
            specs = parse_specs(fields)
        except ValidationError as exc:
            loc = ".".join(str(x) for x in exc.errors()[0]["loc"])
            raise OptionsRejected("INVALID_OPTIONS", f"fields[{loc}] invalid") from exc
        if len({f.name for f in specs}) != len(specs):
            raise OptionsRejected("INVALID_OPTIONS", "duplicate field names")
        fields = [f.model_dump() for f in specs]
        mode = str(opts.get("mode") or "balanced")
        if mode not in MODES:
            raise OptionsRejected("INVALID_OPTIONS", f"mode must be one of {sorted(MODES)}")
        try:
            rules = [r.model_dump(mode="json") for r in parse_rules(opts.get("rules", []))]
        except (ValidationError, ValueError) as exc:
            raise OptionsRejected("INVALID_OPTIONS", "rules invalid") from exc
        out: dict[str, Any] = {"dpi": dpi, "languages": langs, "fields": fields, "engines": engines}
        if (
            opts["languages"] == "auto"
            and self.profile.name == "cpu"
            and local_cpu_engines(engines)
            and (opts.get("auto_template") is True or template == "purchase_receipt")
        ):
            out["script_policy"] = SCRIPT_METHOD
        if type(opts.get("deskew", False)) is not bool:
            raise OptionsRejected("INVALID_OPTIONS", "deskew must be boolean")
        if type(opts.get("scan_recovery", False)) is not bool:
            raise OptionsRejected("INVALID_OPTIONS", "scan_recovery must be boolean")
        if "scan_recovery_version" in opts and (
            not opts.get("scan_recovery") or opts["scan_recovery_version"] not in RECOVERY_METHODS
        ):
            raise OptionsRejected("INVALID_OPTIONS", "unknown or inactive scan recovery version")
        if opts.get("scan_recovery"):
            if opts.get("deskew") is False:
                raise OptionsRejected("INVALID_OPTIONS", "scan_recovery includes deskew")
            out["scan_recovery_policy"] = opts.get("scan_recovery_version", RECOVERY_METHOD)
        if opts.get("deskew") or opts.get("scan_recovery"):
            if not self.supports_scan(engines):
                raise OptionsRejected("INVALID_OPTIONS", "deskew requires local CPU OCR")
            out["deskew_policy"] = DESKEW_METHOD
        if type(opts.get("auto_orient", False)) is not bool:
            raise OptionsRejected("INVALID_OPTIONS", "auto_orient must be boolean")
        if opts.get("auto_orient"):
            if len(engines) != 1 or not self.supports_scan(engines) or "page_turns" in opts:
                raise OptionsRejected(
                    "INVALID_OPTIONS", "auto_orient requires one local CPU engine without manual turns"
                )
            out["auto_orient"] = True
        if "page_languages" in opts:
            if not local_cpu_engines(engines) or self.profile.name != "cpu":
                raise OptionsRejected("INVALID_OPTIONS", "page languages require local CPU OCR")
            try:
                pins = LanguagePins(pages=opts["page_languages"]).pages
            except ValidationError as exc:
                raise OptionsRejected("INVALID_OPTIONS", "invalid page languages") from exc
            if any(int(i) >= self.profile.limits.max_pages for i in pins):
                raise OptionsRejected("INVALID_OPTIONS", "language override exceeds page limit")
            out["page_languages"] = pins
        if "page_turns" in opts:
            try:
                angles = PageTurns(turns=opts["page_turns"]).turns
            except ValidationError as exc:
                raise OptionsRejected("INVALID_OPTIONS", "invalid page turns") from exc
            if any(int(i) >= self.profile.limits.max_pages for i in angles):
                raise OptionsRejected("INVALID_OPTIONS", "page turn exceeds page limit")
            out["page_turns"] = angles
        width = opts.get("page_parallelism", 1)
        if type(width) is not int or width not in (1, 2):
            raise OptionsRejected("INVALID_OPTIONS", "page_parallelism must be 1 or 2")
        if width == 2:
            if len(engines) != 1 or not self.supports_page_pairs(engines[0]):
                raise OptionsRejected(
                    "INVALID_OPTIONS", "page pairs require one local reader and two CPU slots"
                )
            out["page_parallelism"] = 2
        if mode != "balanced":
            out["mode"] = mode
        # The explicit pair must collect independent readings even when the PDF
        # has trusted text. Respect an API client's explicit native-first policy.
        paired = engines == ["E01", "E02"] and mode == "accurate"
        native = str(
            opts.get("native_text")
            or ("off" if paired or any(map(is_custom_ocr, engines)) else self.profile.native_text)
        )
        if native not in ("auto", "verify", "off"):
            raise OptionsRejected("INVALID_OPTIONS", "native_text must be auto, verify or off")
        if native in ("auto", "verify"):
            out["native_text"] = native
        repair = str(opts.get("repair") or self.profile.repair)
        if repair not in ("auto", "off"):
            raise OptionsRejected("INVALID_OPTIONS", "repair must be auto or off")
        if type(opts.get("high_res_roi", False)) is not bool:
            raise OptionsRejected("INVALID_OPTIONS", "high_res_roi must be boolean")
        if opts.get("high_res_roi"):
            if dpi != 200 or repair == "off" or ("E09" not in engines and engines != ["E10"]):
                raise OptionsRejected(
                    "INVALID_OPTIONS", "high_res_roi requires 200 DPI, E09 or E10 and automatic repair"
                )
            out["high_res_roi"] = True
        if repair == "off":
            out["repair"] = repair
        if rules:
            out["rules"] = rules
        if type(opts.get("auto_template", False)) is not bool:
            raise OptionsRejected("INVALID_OPTIONS", "auto_template must be boolean")
        if "body_rules" in opts:
            if (
                scope is None
                or opts.get("schema") is not None
                or fields
                or rules
                or opts.get("auto_template")
            ):
                raise OptionsRejected("INVALID_OPTIONS", "body rules require exclusive template selection")
            try:
                body_route.validate(opts["body_rules"])
                body_schemas = [self.schemas.resolve_for_job(scope, r["schema"]) for r in opts["body_rules"]]
                if len(json.dumps(body_schemas).encode()) > 512 * 1024:
                    raise ValueError
                out.update(
                    body_rules=opts["body_rules"], body_method=body_route.METHOD, body_pins=body_schemas
                )
                body_route.policy(out)
            except (RegistryError, SchemaError, ValueError) as exc:
                raise OptionsRejected(
                    "INVALID_OPTIONS", "check keyword pairs and published versions"
                ) from exc
        if opts.get("auto_template"):
            if opts.get("schema") is not None or fields or rules:
                raise OptionsRejected(
                    "INVALID_OPTIONS", "auto_template cannot be combined with a schema, fields or rules"
                )
            out.update(auto_template=True, template_catalog=template_route.catalog())
        if opts.get("schema") is not None:
            if scope is None:
                raise OptionsRejected("INVALID_SCHEMA", "schema options need a caller scope")
            try:
                out["schema"] = self.schemas.resolve_for_job(scope, opts["schema"])
            except (RegistryError, SchemaError) as exc:
                code = exc.code if isinstance(exc, RegistryError) else "INVALID_SCHEMA"
                raise OptionsRejected(code, str(exc)[:300]) from exc
            out["schema_request"] = opts["schema"]
        extractors = opts.get("extractors")
        if extractors is not None:
            if (
                not isinstance(extractors, list)
                or not extractors
                or len(extractors) > 3
                or not all(isinstance(e, str) for e in extractors)
                or len(set(extractors)) != len(extractors)
                or not set(extractors) <= EXTRACTORS
            ):
                raise OptionsRejected(
                    "INVALID_OPTIONS", f"extractors must be distinct values of {sorted(EXTRACTORS)}"
                )
            if "schema" not in out:
                raise OptionsRejected("INVALID_OPTIONS", "extractors need a schema")
            out["extractors"] = list(extractors)
        skills = opts.get("skills")
        if skills is not None:
            if (
                not isinstance(skills, dict)
                or len(skills) > 8
                or not all(
                    isinstance(k, str) and _SKILL_ID.fullmatch(k) and type(v) is int and 1 <= v <= 9999
                    for k, v in skills.items()
                )
            ):
                raise OptionsRejected("INVALID_OPTIONS", "skills must map up to 8 skill ids to versions")
            if "schema" not in out:
                raise OptionsRejected("INVALID_OPTIONS", "skills need a schema")
            out["skills"] = dict(skills)
        memory = opts.get("memory")
        if memory is not None:
            if memory not in ("on", "off"):
                raise OptionsRejected("INVALID_OPTIONS", "memory must be on or off")
            if "schema" not in out:
                raise OptionsRejected("INVALID_OPTIONS", "memory priors need a schema")
            out["memory"] = memory
        locale = opts.get("locale")
        if locale is not None:
            if locale not in ("zh-CN", "en"):
                raise OptionsRejected("INVALID_OPTIONS", "locale must be zh-CN or en")
            out["locale"] = locale
        return out

    def upload_receipts(self, scope: TenantScope, batch_key: str, keys: list[str]) -> dict[str, Any]:
        """Reconcile interrupted submissions without transferring source files again."""
        authorize(scope, "jobs:create")
        authorize(scope, "jobs:read")
        if not 1 <= len(keys) <= 20 or len(set(keys)) != len(keys):
            raise OptionsRejected("INVALID_OPTIONS", "expected distinct upload keys")
        batch_id = upload_batch_id(scope, batch_key)
        with self.db.tenant_session(scope) as session:
            rows = session.execute(
                select(Job.idempotency_key, Job.id, Document.id, Document.filename, Artifact.size_bytes)
                .join_from(Job, Document, Job.document_id == Document.id)
                .join_from(Document, Artifact, Document.source_artifact_id == Artifact.id)
                .where(
                    Job.tenant_id == scope.tenant_id,
                    Job.workspace_id == scope.workspace_id,
                    Job.created_by == scope.principal_id,
                    Job.idempotency_key.in_(keys),
                    Document.tenant_id == scope.tenant_id,
                    Document.workspace_id == scope.workspace_id,
                    Document.batch_id == batch_id,
                    Document.deleted_at.is_(None),
                    Document.purged_at.is_(None),
                    Artifact.tenant_id == scope.tenant_id,
                    Artifact.workspace_id == scope.workspace_id,
                    Artifact.job_id == Job.id,
                    Artifact.kind == "source",
                    Artifact.tombstoned_at.is_(None),
                    Artifact.purged_at.is_(None),
                )
            )
            by_key = {
                key: {"job_id": job, "document_id": doc, "filename": filename, "size": size}
                for key, job, doc, filename, size in rows
            }
        return {"batch_id": batch_id, "items": [by_key.get(key) for key in keys]}

    def submit(
        self,
        scope: TenantScope,
        filename: str,
        stream: BinaryIO,
        idempotency_key: str | None,
        options: dict[str, Any] | None = None,
        *,
        batch_key: str | None = None,
    ) -> SubmitResult:
        authorize(scope, "jobs:create")
        batch_id = upload_batch_id(scope, batch_key) if batch_key is not None else None
        opts = self.normalize_options(options, scope)
        requested = {k: v for k, v in opts.items() if k not in ("schema", "template_catalog")}
        check_disk_admission(self.var_dir, self.profile.storage)
        staged = self.store.stage_stream(stream, self.profile.limits.max_file_bytes)
        try:
            with staged.path.open("rb") as fh:
                media = validate_media(filename, fh.read(32))
                if media.startswith("application/vnd.openxmlformats") and opts.get("high_res_roi"):
                    raise MediaRejected("INVALID_OPTIONS", "Original PDF crops require a PDF upload")
        except MediaRejected:
            staged.path.unlink(missing_ok=True)
            raise
        digest = hashlib.sha256(
            json.dumps(
                {
                    "source": staged.sha256,
                    "options": requested,
                    "profile": self.profile.name,
                    **({"batch_id": batch_id} if batch_id is not None else {}),
                },
                sort_keys=True,
            ).encode()
        ).hexdigest()
        key = idempotency_key or new_id("idem")
        if len(key) > 200:
            staged.path.unlink(missing_ok=True)
            raise OptionsRejected("INVALID_IDEMPOTENCY_KEY", "too long")
        for _ in range(2):
            existing = self._lookup(scope, key)
            if existing is not None:
                staged.path.unlink(missing_ok=True)
                if existing.request_digest != digest or not self._document_live(scope, existing):
                    raise IdempotencyConflict(key)
                return SubmitResult(existing.id, existing.document_id, True, batch_id)
            try:
                return self._create(scope, staged, media, filename, key, digest, opts, batch_id)
            except IntegrityError:
                continue
            except QuotaExceeded:
                staged.path.unlink(missing_ok=True)
                raise
        raise IdempotencyConflict(key)

    def _workspace_policy(self, s: Session, scope: TenantScope) -> dict[str, Any] | None:
        ws = s.execute(
            select(Workspace).where(
                Workspace.tenant_id == scope.tenant_id, Workspace.id == scope.workspace_id
            )
        ).scalar_one_or_none()
        if ws is None or ws.policy is None:
            return None
        return effective_policy(ws, Ceilings.of(self.profile))

    def _admit(self, s: Session, scope: TenantScope) -> None:
        """Atomic per-tenant and per-workspace active-job counts (FR-22.3); runs before any artifact is
        committed. The smallest applicable limit wins."""
        tenant_lock(s, scope.tenant_id, "admit")
        self._check_capacity(s, scope)

    def _check_capacity(self, s: Session, scope: TenantScope) -> None:
        pol = self._workspace_policy(s, scope)
        if pol is not None:
            ws_active = active_jobs_in_workspace(s, scope.tenant_id, scope.workspace_id, ACTIVE_JOB_STATES)
            if ws_active >= pol["max_active_jobs"]:
                raise QuotaExceeded(
                    "WORKSPACE_QUOTA_EXCEEDED", f"{pol['max_active_jobs']} active jobs per workspace", 30
                )
        active = s.execute(
            select(func.count())
            .select_from(Job)
            .where(Job.tenant_id == scope.tenant_id, Job.status.in_(ACTIVE_JOB_STATES))
        ).scalar_one()
        cap = self.profile.concurrency.max_active_jobs_per_tenant
        if active >= cap:
            raise QuotaExceeded("TENANT_QUOTA_EXCEEDED", f"{cap} active jobs per tenant", 30)

    def _document_live(self, scope: TenantScope, job: Job) -> bool:
        with self.db.tenant_session(scope) as s:
            return document_live(s, scope.tenant_id, job.document_id)

    def _lookup(self, scope: TenantScope, key: str) -> Job | None:
        with self.db.tenant_session(scope) as s:
            return s.execute(
                select(Job).where(
                    Job.tenant_id == scope.tenant_id,
                    Job.workspace_id == scope.workspace_id,
                    Job.idempotency_key == key,
                )
            ).scalar_one_or_none()

    def _create(
        self,
        scope: TenantScope,
        staged: Any,
        media: str,
        filename: str,
        key: str,
        digest: str,
        opts: dict[str, Any],
        batch_id: str | None,
    ) -> SubmitResult:
        with self.db.tenant_session(scope) as s:
            self._admit(s, scope)
            self._check_engine_memory(opts)
            repo = Repo(s, scope)
            job_id, doc_id = new_id("job"), new_id("doc")
            art = self.store.commit(
                repo, staged, kind="source", media_type=media, job_id=job_id, visible=True
            )
            repo.add(
                Document(
                    id=doc_id,
                    batch_id=batch_id,
                    tenant_id=scope.tenant_id,
                    workspace_id=scope.workspace_id,
                    source_artifact_id=art.id,
                    filename=safe_filename(filename),
                    media_type=media,
                    sha256=art.sha256,
                )
            )
            s.flush()
            created = self._enqueue(s, scope, repo, job_id, doc_id, key, digest, opts)
            return SubmitResult(created.job_id, created.document_id, created.replayed, batch_id)

    @staticmethod
    def _check_recovery(repo: Repo, source: Job, batch_id: str) -> None:
        # Match the batch list ordering, even when the last attempt produced no revision.
        doc = repo.get_for_update(Document, source.document_id)
        jobs = repo.select(Job).where(Job.document_id == source.document_id).with_only_columns(Job.id)
        latest = repo.s.scalar(jobs.order_by(Job.created_at.desc(), Job.id.desc()).limit(1))
        if (
            doc is None
            or doc.deleted_at
            or doc.batch_id != batch_id
            or latest != source.id
            or source.status not in {JobStatus.FAILED, JobStatus.PARTIAL, JobStatus.CANCELLED}
            or repo.s.scalar(jobs.where(Job.status.in_(ACTIVE_JOB_STATES)).limit(1))
        ):
            raise OptionsRejected("BATCH_CHANGED", "refresh the batch before recovering this file")
        if source.result_revision is not None:
            current = repo.s.scalar(
                repo.select(RevisionRow)
                .where(RevisionRow.document_id == doc.id)
                .order_by(RevisionRow.revision.desc())
                .limit(1)
            )
            if current is None or current.job_id != source.id:
                raise OptionsRejected("BATCH_CHANGED", "the current result has changed")

    def reprocess(
        self,
        scope: TenantScope,
        document_id: str,
        idempotency_key: str | None,
        options: dict[str, Any] | None = None,
        *,
        rerun_of: str | None = None,
        recovery_batch: str | None = None,
        split: SplitRequest | None = None,
        require_latest: bool = False,
        change_deskew: bool = False,
        change_engine: bool = False,
        language_patch: dict[str, str] | None = None,
    ) -> SubmitResult:
        """A new job over an existing live document; it finalizes as that document's next revision, so
        earlier revisions, their review items and decisions stay as history and become stale."""
        authorize(scope, "jobs:create")
        if recovery_batch is not None:
            authorize(scope, "jobs:read")
            if (
                not rerun_of
                or not idempotency_key
                or require_latest
                or change_engine
                or change_deskew
                or language_patch
            ):
                raise OptionsRejected("INVALID_BATCH_RECOVERY", "expected a keyed retry without overrides")
        if change_engine:
            authorize(scope, "jobs:read")
            authorize(scope, "evidence:sensitive")
            if not rerun_of or split or not require_latest:
                raise OptionsRejected("INVALID_OCR_SOURCE", "expected latest local source")
        if split is not None:
            authorize(scope, "jobs:read")
            authorize(scope, "evidence:sensitive")
            if options:
                raise OptionsRejected("INVALID_OPTIONS", "split does not accept OCR or provider options")
            check_disk_admission(self.var_dir, self.profile.storage)
        if rerun_of is not None:
            authorize(scope, "trace:read")
        opts = {} if split else self.normalize_options(options, scope)
        requested = {k: v for k, v in opts.items() if k not in ("schema", "template_catalog")}
        key = idempotency_key or new_id("idem")
        if len(key) > 200:
            raise OptionsRejected("INVALID_IDEMPOTENCY_KEY", "too long")
        with self.db.tenant_session(scope) as s:
            doc = Repo(s, scope).get(Document, document_id)
            if doc is None or not document_live(s, scope.tenant_id, document_id):
                raise LookupError(document_id)
            sha = doc.sha256
        digest = hashlib.sha256(
            json.dumps(
                {
                    "source": sha,
                    "document": document_id,
                    "options": requested,
                    "profile": self.profile.name,
                    **({"split": split.model_dump(mode="json")} if split else {}),
                    **(
                        {"intent": "local-ocr"}
                        if change_engine
                        else {"intent": "deskew"}
                        if change_deskew
                        else {"intent": "page-languages", "changes": language_patch}
                        if language_patch
                        else {"intent": "page-turns"}
                        if require_latest
                        else {}
                    ),
                    **({"recovery_batch": recovery_batch} if recovery_batch is not None else {}),
                    **({"rerun_of": rerun_of} if rerun_of is not None else {}),
                },
                sort_keys=True,
            ).encode()
        ).hexdigest()
        for _ in range(2):
            existing = self._lookup(scope, key)
            if existing is not None:
                if existing.request_digest != digest or not self._document_live(scope, existing):
                    raise IdempotencyConflict(key)
                return SubmitResult(existing.id, existing.document_id, True)
            try:
                with self.db.tenant_session(scope) as s:
                    tenant_lock(s, scope.tenant_id, "admit")
                    if recovery_batch is not None:
                        # The first submit may have committed while this caller waited for admission.
                        # Resolve a duplicate before checking capacity or testing for a newer attempt.
                        previous = s.scalar(Repo(s, scope).select(Job).where(Job.idempotency_key == key))
                        if previous is not None:
                            if previous.request_digest != digest or not document_live(
                                s, scope.tenant_id, document_id
                            ):
                                raise IdempotencyConflict(key)
                            return SubmitResult(previous.id, document_id, True)
                    self._check_capacity(s, scope)
                    if not document_live(s, scope.tenant_id, document_id):
                        raise LookupError(document_id)
                    repo = Repo(s, scope)
                    if rerun_of is not None:
                        source = repo.get_for_update(Job, rerun_of)
                        if source is None or source.document_id != document_id:
                            raise LookupError(rerun_of)
                        if not JobStatus(source.status).terminal:
                            raise OptionsRejected("JOB_NOT_TERMINAL", "cannot rerun an active job")
                        if recovery_batch is not None:
                            self._check_recovery(repo, source, recovery_batch)
                    job_id = new_id("job")
                    if require_latest:
                        repo.get_for_update(Document, document_id)
                        latest = s.scalar(
                            repo.select(RevisionRow)
                            .where(RevisionRow.document_id == document_id)
                            .order_by(RevisionRow.revision.desc())
                            .limit(1)
                        )
                        if latest is None or latest.job_id != rerun_of:
                            if change_engine:
                                raise LocalOCRConflict("STALE_LOCAL_OCR")
                            raise IdempotencyConflict(
                                "STALE_DESKEW"
                                if change_deskew
                                else "STALE_PAGE_LANGUAGES"
                                if language_patch
                                else "STALE_PAGE_TURNS"
                            )
                        if (
                            change_engine
                            and s.scalar(
                                repo.select(Job)
                                .where(Job.document_id == document_id, Job.status.in_(ACTIVE_JOB_STATES))
                                .limit(1)
                            )
                            is not None
                        ):
                            raise LocalOCRConflict("OCR_IN_PROGRESS")
                    self._check_engine_memory(opts)
                    if split:
                        opts = self._pin_split(repo, document_id, job_id, split)
                    result = self._enqueue(s, scope, repo, job_id, document_id, key, digest, opts)
                    if rerun_of is not None:
                        emit(s, scope.tenant_id, rerun_of, "job.rerun", {"code": result.job_id})
                    return result
            except IntegrityError:
                continue
        raise IdempotencyConflict(key)

    def _pin_split(self, repo: Repo, document_id: str, job_id: str, request: SplitRequest) -> dict[str, Any]:
        doc = repo.get_for_update(Document, document_id)
        if doc is None or doc.deleted_at or not doc.source_artifact_id:
            raise LookupError(document_id)
        row = repo.s.scalars(
            repo.select(RevisionRow)
            .where(RevisionRow.document_id == doc.id)
            .order_by(RevisionRow.revision.desc())
            .limit(1)
        ).first()
        if row is None or row.revision != request.revision or row.ir_sha256 != request.revision_sha256:
            raise IdempotencyConflict("STALE_SPLIT")
        if (
            hashlib.sha256(json.dumps(row.ir, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
            != row.ir_sha256
        ):
            raise OptionsRejected("INVALID_HANDOFF", "revision digest mismatch")
        pages = row.ir["document"]["pages"]
        policy = self._workspace_policy(repo.s, repo.scope)
        if len(pages) > self.profile.limits.max_pages or (
            policy and len(pages) > policy["max_pages_per_job"]
        ):
            raise OptionsRejected("TOO_MANY_PAGES", "split exceeds current page budget")
        try:
            request.check_pages(pages)
        except ValueError as exc:
            raise OptionsRejected(
                str(exc), "ranges must cover the full document and exclude failed pages from extraction"
            ) from exc
        # Freeze only the parsed evidence and OCR-level checks. Field decisions
        # and model proposals from the previous extraction are never inputs.
        verified = row.ir["verification"]
        snapshot = {
            "document": row.ir["document"],
            "page_artifacts": row.ir["page_artifacts"],
            "verification": {
                **verified,
                "reviews": [r for r in verified["reviews"] if not r["target"].startswith("field:")],
            },
        }
        raw = json.dumps(snapshot, sort_keys=True, ensure_ascii=False).encode()
        if len(raw) > self.profile.limits.max_file_bytes:
            raise OptionsRejected("SPLIT_TOO_LARGE", "parsed input exceeds the context limit")
        art = self.store.put_bytes(
            repo,
            raw,
            kind="draft_ir",
            media_type="application/json",
            job_id=job_id,
            parent_id=doc.source_artifact_id,
        )
        pin = SplitPin(request=request, digests=request.schemas(), input_id=art.id, input_sha256=art.sha256)
        return {"split": pin.model_dump(mode="json")}

    def _enqueue(
        self,
        s: Session,
        scope: TenantScope,
        repo: Repo,
        job_id: str,
        doc_id: str,
        key: str,
        digest: str,
        opts: dict[str, Any],
    ) -> SubmitResult:
        if "schema" in opts and "skills" not in opts:
            pins = active_pins(s, scope.tenant_id, scope.workspace_id)
            if pins:
                opts = {**opts, "skills": pins}
        opt_in = frozenset(
            REMOTE_EXTRACTOR_TOOLS[e] for e in opts.get("extractors", []) if e in REMOTE_EXTRACTOR_TOOLS
        )
        if opts.get("high_res_roi"):
            opt_in |= frozenset({"page.render_roi"})
        if opts.get("split"):
            pin = SplitPin.model_validate(opts["split"])
            plan = compile_split_plan(job_id, pin.fingerprint(), len(pin.request.ranges))
        else:
            plan = compile_default_plan(
                job_id,
                opts["engines"],
                self.profile.limits.max_pages,
                opt_in=opt_in,
                page_pairs=opts.get("page_parallelism") == 2,
            )
        snapshot = config_snapshot(self.profile, self._workspace_policy(s, scope))
        job = repo.add(
            Job(
                id=job_id,
                tenant_id=scope.tenant_id,
                workspace_id=scope.workspace_id,
                document_id=doc_id,
                created_by=scope.principal_id,
                status=JobStatus.QUEUED.value,
                profile=self.profile.name,
                idempotency_key=key,
                request_digest=digest,
                budget_units=self.profile.budgets.default_job_cost_units,
                deadline_at=now() + timedelta(seconds=self.profile.budgets.default_job_wall_seconds),
            )
        )
        s.flush()
        pr = PlanRevisionRow(
            id=new_id("plan"),
            tenant_id=scope.tenant_id,
            job_id=job_id,
            revision=1,
            plan=plan.to_json(),
            digest=plan.digest,
        )
        s.add(pr)
        job.plan_revision_id = pr.id
        enqueue_nodes(
            s,
            job,
            [
                (n.node_id, n.stage, list(n.depends_on), work_envelope(plan, n, opts, job, snapshot))
                for n in plan.nodes
            ],
        )
        emit(s, scope.tenant_id, job_id, "job.queued", {"plan_digest": plan.digest})
        return SubmitResult(job_id, doc_id, False)
