"""Dead letters and authorized reruns (FR-35.3).

A dead letter is this system's own failed task, reported by code only - never its payload, result or
document text. Nothing resumes a dead letter in place: an operator who may both read traces and create
jobs starts a *new* run over the same live document with the same pinned options; it is linked to the
original by an event, goes through admission, quotas and the current authorization like any other job,
and finalizes as the document's next revision (earlier revisions and their reviews become stale).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from omniocr.agent_runtime.stops import stop_reason
from omniocr.domain.deskew import METHOD as DESKEW_METHOD
from omniocr.domain.first_read import is_local_ocr_id
from omniocr.domain.ids import TenantScope, new_id
from omniocr.domain.scan_recovery import METHOD as RECOVERY_METHOD
from omniocr.domain.scan_recovery import METHODS as RECOVERY_METHODS
from omniocr.domain.script import METHOD as SCRIPT_METHOD
from omniocr.domain.script import LanguagePatch, local_cpu_engines
from omniocr.domain.states import JobStatus, NodeStatus
from omniocr.identity.service import authorize
from omniocr.intake.retention import document_live
from omniocr.observability.trace import code_only
from omniocr.operations import body_route, template_route
from omniocr.operations.page_turns import PageTurns
from omniocr.operations.splits import SplitPin
from omniocr.schema.templates import TEMPLATES
from omniocr.storage.models import Job, PageRow, RevisionRow, WorkItem

if TYPE_CHECKING:
    from omniocr.app_context import AppContext


class RerunRefused(RuntimeError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def dead_letters(ctx: AppContext, scope: TenantScope, limit: int = 50) -> list[dict[str, Any]]:
    authorize(scope, "trace:read")
    out: list[dict[str, Any]] = []
    with ctx.db.tenant_session(scope) as s:
        jobs = (
            s.execute(
                select(Job)
                .where(
                    Job.tenant_id == scope.tenant_id,
                    Job.workspace_id == scope.workspace_id,
                    Job.status.in_((JobStatus.FAILED.value, JobStatus.PARTIAL.value)),
                )
                .order_by(Job.updated_at.desc())
                .limit(limit)
            )
            .scalars()
            .all()
        )
        for job in jobs:
            if not document_live(s, scope.tenant_id, job.document_id):
                continue
            latest: dict[str, WorkItem] = {}
            for it in s.execute(select(WorkItem).where(WorkItem.job_id == job.id)).scalars():
                if it.node_id not in latest or it.attempt > latest[it.node_id].attempt:
                    latest[it.node_id] = it
            failed = [it for it in latest.values() if it.status == NodeStatus.FAILED.value]
            out.append(
                {
                    "job_id": job.id,
                    "status": job.status,
                    "error_code": code_only(job.error_code),
                    "stop_reason": stop_reason(job.error_code),
                    "failed_nodes": [
                        {
                            "node_id": it.node_id,
                            "attempt": it.attempt,
                            "error_code": code_only(it.error_code),
                            "stop_reason": stop_reason(it.error_code),
                        }
                        for it in sorted(failed, key=lambda i: i.node_id)
                    ],
                    "updated_at": job.updated_at.isoformat(),
                }
            )
    return out


def replay_options(stored: dict[str, Any]) -> dict[str, Any]:
    """Turn a job's normalized options back into a request that pins the same schema snapshot: a
    registry pin replays its exact version (never "latest"), templates and inline documents by content."""
    if stored.get("split"):
        split = SplitPin.model_validate(stored["split"])
        if split.request.schemas() != split.digests:
            raise RerunRefused("TEMPLATE_CATALOG_CHANGED")
        return {}
    if stored.get("auto_template") and stored.get("template_catalog") != template_route.catalog():
        raise RerunRefused("TEMPLATE_CATALOG_CHANGED")
    options = {k: v for k, v in stored.items() if k not in ("schema", "schema_request", "template_catalog")}
    if "body_rules" in stored:
        try:
            body_route.policy(stored)
            pins = options.pop("body_pins")
            options.pop("body_method")
            if any(p["source"] == "template" and TEMPLATES.get(p["name"]) != p["document"] for p in pins):
                raise ValueError
        except (KeyError, ValueError, TypeError) as exc:
            raise RerunRefused("TEMPLATE_CATALOG_CHANGED") from exc
    if "deskew_policy" in options:
        ids = options.get("engines")
        if (
            options.pop("deskew_policy") != DESKEW_METHOD
            or not isinstance(ids, list)
            or not (local_cpu_engines(ids) or (len(ids) == 1 and is_local_ocr_id(ids[0])))
        ):
            raise RerunRefused("DESKEW_POLICY_CHANGED")
        options["deskew"] = True
    if "scan_recovery_policy" in options:
        version = options.pop("scan_recovery_policy")
        if version not in RECOVERY_METHODS or not options.get("deskew"):
            raise RerunRefused("SCAN_RECOVERY_POLICY_CHANGED")
        options["scan_recovery"] = True
        options["scan_recovery_version"] = version
    if "script_policy" in options:
        if (
            options.pop("script_policy") != SCRIPT_METHOD
            or options.get("languages") != "chi_sim"
            or not local_cpu_engines(options.get("engines"))
        ):
            raise RerunRefused("SCRIPT_POLICY_CHANGED")
        options["languages"] = "auto"
    # The persisted form omits these two values. Reapply what the runner executed even if
    # the active profile has since changed its defaults.
    options.setdefault("native_text", "off")
    options.setdefault("repair", "auto")
    pin = stored.get("schema")
    if pin:
        if pin["source"] == "registry":
            options["schema"] = {"name": pin["name"], "version": pin["version"]}
        elif pin["source"] == "template" and (
            "document" not in pin or TEMPLATES.get(pin["name"]) == pin["document"]
        ):
            options["schema"] = {"template": pin["name"]}
        else:
            options["schema"] = {"inline": pin["document"]}
    return options


def local_ocr_targets(ctx: AppContext, source: list[str], *, largest_page: int) -> list[dict[str, str]]:
    """Offer only loaded local raster engines that can handle the source page dimensions."""
    from omniocr.engines.mineru4 import MinerU4
    from omniocr.engines.paddle_mobile import PaddleMobile
    from omniocr.engines.ppv5 import MobileCPU
    from omniocr.engines.tesseract import TesseractCliProvider

    if not ctx.intake.supports_scan(source):
        return []
    targets = []
    for eid, provider_type in (
        ("E01", MinerU4),
        ("E04", PaddleMobile),
        ("E09", TesseractCliProvider),
        ("E10", MobileCPU),
    ):
        if eid in source or not ctx.intake.supports_scan([eid]):
            continue
        provider = ctx.providers.get(eid)
        if not isinstance(provider, provider_type) or provider.health().state.value != "ready":
            continue
        limit = provider.capabilities().max_pixels
        if limit and largest_page > limit:
            continue
        targets.append({"id": eid, "name": ctx.registry.get(eid).name})
    from omniocr.engines.custom import LocalChatOCR

    for eid, custom in ctx.providers.items():
        if not isinstance(custom, LocalChatOCR) or eid in source or not ctx.intake.supports_scan([eid]):
            continue
        limit = custom.capabilities().max_pixels
        if custom.health().state.value == "configured" and (not limit or largest_page <= limit):
            targets.append({"id": eid, "name": ctx.registry.get(eid).name})
    return targets


def rerun(
    ctx: AppContext,
    scope: TenantScope,
    job_id: str,
    idempotency_key: str | None,
    *,
    template: str | None = None,
    recovery_batch: str | None = None,
    correction: PageTurns | None = None,
    language_patch: LanguagePatch | None = None,
    deskew: bool | None = None,
    scan_recovery: bool = False,
    local_engine: str | None = None,
) -> dict[str, Any]:
    authorize(scope, "trace:read")
    authorize(scope, "jobs:create")
    if recovery_batch is not None:
        authorize(scope, "jobs:read")
        if (
            not idempotency_key
            or not idempotency_key.strip()
            or template is not None
            or correction
            or language_patch
            or deskew is not None
            or scan_recovery
            or local_engine is not None
        ):
            raise RerunRefused("INVALID_BATCH_RECOVERY")
    with ctx.db.tenant_session(scope) as s:
        job = s.execute(
            select(Job).where(
                Job.tenant_id == scope.tenant_id, Job.workspace_id == scope.workspace_id, Job.id == job_id
            )
        ).scalar_one_or_none()
        if job is None or not document_live(s, scope.tenant_id, job.document_id):
            raise LookupError(job_id)
        if not JobStatus(job.status).terminal:
            raise RerunRefused("JOB_NOT_TERMINAL")
        first = (
            s.execute(select(WorkItem).where(WorkItem.job_id == job.id).order_by(WorkItem.created_at))
            .scalars()
            .first()
        )
        if first is None:
            raise RerunRefused("NOTHING_TO_RERUN")
        options = replay_options(first.payload["options"])
        record = first.payload["options"].get("split")
        split = SplitPin.model_validate(record).request if record else None
        if local_engine is not None:
            authorize(scope, "evidence:sensitive")
            authorize(scope, "jobs:read")
            if (
                split
                or job.profile != "cpu"
                or job.result_revision is None
                or template is not None
                or correction
                or language_patch
                or deskew is not None
                or scan_recovery
            ):
                raise RerunRefused("INVALID_OCR_SOURCE")
            largest = max(
                (
                    (w or 0) * (h or 0)
                    for w, h in s.execute(
                        select(PageRow.width_px, PageRow.height_px).where(
                            PageRow.tenant_id == scope.tenant_id, PageRow.job_id == job.id
                        )
                    )
                ),
                default=0,
            )
            if local_engine not in {
                t["id"] for t in local_ocr_targets(ctx, options["engines"], largest_page=largest)
            }:
                raise RerunRefused("LOCAL_OCR_UNAVAILABLE")
            # Re-render the original, retaining resolution, rotation, deskew and schema pins.
            # Do not short-circuit the selected engine through a native PDF text layer.
            options.update(engines=[local_engine], native_text="off", languages="auto")
            options.pop("high_res_roi", None)
            options.pop("page_languages", None)
            options.pop("page_parallelism", None)
        if type(scan_recovery) is not bool or (scan_recovery and deskew is not True):
            raise RerunRefused("INVALID_DESKEW_SOURCE")
        if deskew is not None:
            authorize(scope, "evidence:sensitive")
            if (
                split
                or template
                or correction
                or language_patch
                or job.result_revision is None
                or job.profile != "cpu"
                or ctx.profile.name != "cpu"
                or not ctx.intake.supports_scan(options["engines"])
                or type(deskew) is not bool
            ):
                raise RerunRefused("INVALID_DESKEW_SOURCE")
            # Explicitly enabling scan recovery targets the current method. Ordinary
            # reruns bypass this branch and retain the policy pinned by replay_options.
            same_policy = not scan_recovery or options.get("scan_recovery_version") == RECOVERY_METHOD
            if (
                same_policy
                and bool(options.get("deskew")) == deskew
                and bool(options.get("scan_recovery")) == scan_recovery
            ):
                raise RerunRefused("DESKEW_UNCHANGED")
            options["deskew"] = deskew
            options.pop("scan_recovery_version", None)
            options["scan_recovery"] = scan_recovery
        if language_patch is not None:
            authorize(scope, "evidence:sensitive")
            if (
                split
                or template
                or correction
                or job.result_revision is None
                or job.profile != "cpu"
                or ctx.profile.name != "cpu"
                or not local_cpu_engines(options["engines"])
            ):
                raise RerunRefused("INVALID_LANGUAGE_SOURCE")
            available_languages = s.scalar(
                select(RevisionRow.ir["page_languages"]).where(
                    RevisionRow.tenant_id == scope.tenant_id,
                    RevisionRow.workspace_id == scope.workspace_id,
                    RevisionRow.job_id == job.id,
                    RevisionRow.document_id == job.document_id,
                    RevisionRow.revision == job.result_revision,
                )
            )
            if not isinstance(available_languages, dict) or not set(language_patch.pages) <= set(
                available_languages
            ):
                raise RerunRefused("INVALID_LANGUAGE_PAGE")
            pins = dict(options.get("page_languages", {}))
            for index, language in language_patch.pages.items():
                if language == "inherit":
                    pins.pop(index, None)
                else:
                    pins[index] = language
            if pins == options.get("page_languages", {}):
                raise RerunRefused("LANGUAGES_UNCHANGED")
            if pins:
                options["page_languages"] = pins
            else:
                options.pop("page_languages", None)
            options.pop("page_parallelism", None)
        if correction is not None:
            authorize(scope, "evidence:sensitive")
            if split or template or job.result_revision is None:
                raise RerunRefused("INVALID_TURN_SOURCE")
            available = dict(
                s.execute(
                    select(PageRow.page_index, PageRow.render_meta["applied_turn"].as_integer()).where(
                        PageRow.job_id == job.id, PageRow.render_artifact_id.is_not(None)
                    )
                )
                .tuples()
                .all()
            )
            if not all(int(i) in available for i in correction.turns):
                raise RerunRefused("INVALID_TURN_PAGE")
            # Freeze all effective page directions before composing the user's relative turns.
            # Undo to zero must not trigger the detector again on the next revision.
            previous = options.pop("page_turns", {})
            if options.pop("auto_orient", False):
                previous = {str(i): angle for i, angle in available.items() if angle}
            angles = correction.compose(previous)
            if angles:
                options["page_turns"] = angles
        if split and job.result_revision is not None:
            # Reuse the completed job's own immutable result. Never silently
            # move to a later revision with potentially different page order.
            digest = s.scalar(
                select(RevisionRow.ir_sha256).where(
                    RevisionRow.tenant_id == scope.tenant_id,
                    RevisionRow.workspace_id == scope.workspace_id,
                    RevisionRow.job_id == job.id,
                    RevisionRow.document_id == job.document_id,
                    RevisionRow.revision == job.result_revision,
                )
            )
            if not digest:
                raise RerunRefused("NOTHING_TO_RERUN")
            split = split.model_copy(update={"revision": job.result_revision, "revision_sha256": digest})
        if template is not None:
            if not options.get("auto_template") or template not in template_route.CUES:
                raise RerunRefused("INVALID_TEMPLATE_OVERRIDE")
            del options["auto_template"]
            options["schema"] = {"template": template}
    res = ctx.intake.reprocess(
        scope,
        job.document_id,
        idempotency_key or new_id("rerun"),
        options,
        rerun_of=job_id,
        recovery_batch=recovery_batch,
        split=split,
        require_latest=correction is not None
        or language_patch is not None
        or deskew is not None
        or local_engine is not None,
        change_engine=local_engine is not None,
        change_deskew=deskew is not None,
        language_patch=dict(language_patch.pages) if language_patch else None,
    )
    return {
        "job_id": res.job_id,
        "rerun_of": job_id,
        "replayed": res.replayed,
        **({"batch_id": recovery_batch, "document_id": res.document_id} if recovery_batch else {}),
    }
