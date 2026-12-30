"""Experience cases (FR-30.4): collect -> dedupe -> reproduce -> attribute -> fixture -> propose -> rerun ->
independent approval -> limited enablement -> audited rollback.

A case stores codes, references and a short expected behaviour, never document text: free text is screened
for instructions, secrets and value-like digit runs. Cases from evaluation corpora (``eval:<group>``) are
refused unless the group falls in the development split, so frozen test and calibration groups - and every
variant sharing their source group - cannot flow back into runtime experience. A change to the evaluator
is registered separately from a product change. Consolidation is an authorized internal action whose output
is a list of draft proposals; nothing here edits a skill, schema, policy or model."""

from __future__ import annotations

import hashlib
import re
from datetime import timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from omniocr.calibration.upper_bound import split_by_source_group
from omniocr.domain.ids import TenantScope, new_id
from omniocr.identity.service import authorize
from omniocr.memory.service import CODE, MemoryStoreError, aware, screen_text
from omniocr.pipeline.queue import now
from omniocr.storage.db import Database
from omniocr.storage.models import AuditEvent, CaseRecordRow, Job

SOURCE_KINDS = frozenset({"review_feedback", "rule_diagnosis", "authorized_shadow", "sampled_audit"})
FIX_TARGETS = frozenset({"skill", "schema", "policy", "evaluator"})
FLOW: dict[str, frozenset[str]] = {
    "collected": frozenset({"reproduced", "rejected"}),
    "reproduced": frozenset({"attributed", "rejected"}),
    "attributed": frozenset({"fixture_written", "rejected"}),
    "fixture_written": frozenset({"proposed", "rejected"}),
    "proposed": frozenset({"rerun_passed", "rejected"}),
    "rerun_passed": frozenset({"approved", "rejected"}),
    "approved": frozenset({"enabled"}),
    "enabled": frozenset({"rolled_back"}),
}
APPROVAL_STEPS = frozenset({"approved", "enabled", "rolled_back"})
REUSABLE = frozenset({"approved", "enabled"})
VALUE_RUN = re.compile(r"\d{6,}")
REF = re.compile(r"^[a-z][a-z0-9_.\-]{1,79}@[0-9]{1,4}$")
GROUP = re.compile(r"^(eval:)?[a-z0-9][a-z0-9_.\-]{0,62}$")
DEFAULT_RETENTION = timedelta(days=180)


def held_out(group: str) -> bool:
    if not group.startswith("eval:"):
        return False
    return not split_by_source_group([group], lambda g: g)["dev"]


def _text(v: Any, what: str, n: int) -> str:
    if not isinstance(v, str) or not 1 <= len(v) <= n:
        raise MemoryStoreError("CASE_FIELD_INVALID", what, 422)
    screen_text(v, what)
    if VALUE_RUN.search(v):
        raise MemoryStoreError(
            "CASE_CONTAINS_VALUES", f"{what} must describe behaviour, not copy values", 422
        )
    return v


def _code(v: Any, what: str) -> str:
    if not isinstance(v, str) or not CODE.match(v):
        raise MemoryStoreError("CASE_FIELD_INVALID", f"{what} must be an UPPER_SNAKE code", 422)
    return v


def case_json(r: CaseRecordRow) -> dict[str, Any]:
    left = aware(r.retain_until)
    assert left is not None
    return {
        "id": r.id,
        "task_bucket": r.task_bucket,
        "source_kind": r.source_kind,
        "source_group": r.source_group,
        "trace_ref": r.trace_ref,
        "symptom": r.symptom,
        "root_cause": r.root_cause,
        "evidence_version": r.evidence_version,
        "expected_behavior": r.expected_behavior,
        "candidate_fix": r.candidate_fix,
        "change_target": r.change_target,
        "status": r.status,
        "fixture_ref": r.fixture_ref,
        "review_ref": r.review_ref,
        "duplicates": r.duplicates,
        "reusable": r.status in REUSABLE,
        "retention_days_left": max(0, (left - now()).days),
        "version": r.version,
        "etag": f"case-{r.id}-v{r.version}",
        "history": r.history,
    }


class CaseService:
    def __init__(self, db: Database, retention: timedelta = DEFAULT_RETENTION) -> None:
        self.db = db
        self.retention = retention

    def _audit(self, s: Session, scope: TenantScope, action: str, target: str, data: dict[str, Any]) -> None:
        s.add(
            AuditEvent(
                id=new_id("aud"),
                tenant_id=scope.tenant_id,
                actor=scope.principal_id,
                action=action,
                target=target,
                data=data,
                scope_workspace_id=scope.workspace_id,
            )
        )

    def _row(self, s: Session, scope: TenantScope, case_id: str) -> CaseRecordRow:
        row = s.execute(
            select(CaseRecordRow)
            .where(
                CaseRecordRow.tenant_id == scope.tenant_id,
                CaseRecordRow.workspace_id == scope.workspace_id,
                CaseRecordRow.id == case_id,
            )
            .with_for_update()
        ).scalar_one_or_none()
        if row is None:
            raise MemoryStoreError("NOT_FOUND", case_id, 404)
        return row

    def collect(self, scope: TenantScope, body: dict[str, Any]) -> dict[str, Any]:
        authorize(scope, "cases:write")
        kind = body.get("source_kind")
        if kind not in SOURCE_KINDS:
            raise MemoryStoreError("CASE_SOURCE_INVALID", f"one of {sorted(SOURCE_KINDS)}", 422)
        group = body.get("source_group")
        if not isinstance(group, str) or not GROUP.match(group):
            raise MemoryStoreError("CASE_FIELD_INVALID", "source_group", 422)
        if held_out(group):
            raise MemoryStoreError(
                "HELD_OUT_SOURCE_GROUP", "test and calibration groups never become runtime experience", 422
            )
        bucket = _code(str(body.get("task_bucket", "")).upper(), "task_bucket")
        symptom = _code(body.get("symptom"), "symptom")
        expected = body.get("expected_behavior")
        fp = hashlib.sha256(f"{bucket}|{symptom}|{group}".encode()).hexdigest()
        with self.db.tenant_session(scope) as s:
            dup = s.execute(
                select(CaseRecordRow).where(
                    CaseRecordRow.tenant_id == scope.tenant_id,
                    CaseRecordRow.workspace_id == scope.workspace_id,
                    CaseRecordRow.fingerprint == fp,
                )
            ).scalar_one_or_none()
            if dup is not None:
                dup.duplicates += 1
                return case_json(dup) | {"deduplicated": True}
            row = CaseRecordRow(
                id=new_id("case"),
                tenant_id=scope.tenant_id,
                workspace_id=scope.workspace_id,
                task_bucket=bucket,
                source_kind=kind,
                source_group=group,
                symptom=symptom,
                expected_behavior=_text(expected, "expected_behavior", 300) if expected is not None else None,
                review_ref=_code_ref(body.get("review_ref")),
                status="collected",
                fingerprint=fp,
                created_by=scope.principal_id,
                retain_until=now() + self.retention,
                history=[{"status": "collected", "by": scope.principal_id, "at": now().isoformat()}],
            )
            s.add(row)
            self._audit(s, scope, "case.collected", row.id, {"symptom": symptom})
            s.flush()
            return case_json(row)

    def advance(
        self, scope: TenantScope, case_id: str, to: str, body: dict[str, Any], if_match: str | None
    ) -> dict[str, Any]:
        authorize(scope, "cases:approve" if to in APPROVAL_STEPS else "cases:write")
        with self.db.tenant_session(scope) as s:
            row = self._row(s, scope, case_id)
            if if_match is None or if_match.strip('"') != f"case-{row.id}-v{row.version}":
                raise MemoryStoreError("PRECONDITION_FAILED", "If-Match must carry the current ETag", 412)
            if to not in FLOW.get(row.status, frozenset()):
                raise MemoryStoreError("INVALID_TRANSITION", f"{row.status} -> {to}")
            if to == "reproduced":
                trace = body.get("trace_ref")
                job = s.execute(
                    select(Job).where(
                        Job.tenant_id == scope.tenant_id,
                        Job.workspace_id == scope.workspace_id,
                        Job.id == str(trace),
                    )
                ).scalar_one_or_none()
                if job is None:
                    raise MemoryStoreError(
                        "TRACE_NOT_FOUND", "reproduce against a job in this workspace", 422
                    )
                row.trace_ref = job.id
                row.evidence_version = f"{job.document_id}@r{job.result_revision or 0}"
            elif to == "attributed":
                row.root_cause = _code(body.get("root_cause"), "root_cause")
            elif to == "fixture_written":
                ref = body.get("fixture_ref")
                if not isinstance(ref, str) or not REF.match(ref):
                    raise MemoryStoreError("CASE_FIELD_INVALID", "fixture_ref must be name@version", 422)
                row.fixture_ref = ref
            elif to == "proposed":
                fix = body.get("candidate_fix") or {}
                target, ref = fix.get("target"), fix.get("ref")
                if target not in FIX_TARGETS or not isinstance(ref, str) or not REF.match(ref):
                    raise MemoryStoreError("CASE_FIELD_INVALID", "candidate_fix needs target and ref", 422)
                row.candidate_fix = {
                    "target": target,
                    "ref": ref,
                    "summary": _text(fix.get("summary"), "summary", 200),
                }
                row.change_target = "evaluator" if target == "evaluator" else "product"
            elif to == "rerun_passed":
                rerun = body.get("rerun") or {}
                if (
                    rerun.get("fixture_ref") != row.fixture_ref
                    or rerun.get("before") != "fail"
                    or rerun.get("after") != "pass"
                ):
                    raise MemoryStoreError(
                        "RERUN_NOT_SHOWN", "the case fixture must fail before and pass after the fix", 422
                    )
            elif to == "approved":
                movers = {h["by"] for h in row.history}
                if scope.principal_id in movers:
                    raise MemoryStoreError("SELF_APPROVAL", "the approver must not have worked the case", 403)
                row.reviewed_by = scope.principal_id
            elif to == "enabled":
                if body.get("scope") not in ("workspace", "shadow"):
                    raise MemoryStoreError("CASE_FIELD_INVALID", "enable for workspace or shadow only", 422)
            elif to in ("rolled_back", "rejected"):
                _code(body.get("reason"), "reason")
            step = {"status": to, "by": scope.principal_id, "at": now().isoformat()}
            if "reason" in body or "scope" in body:
                step |= {k: str(body[k])[:64] for k in ("reason", "scope") if k in body}
            row.history = [*row.history, step]
            row.status, row.version = to, row.version + 1
            self._audit(s, scope, f"case.{to}", row.id, {"change_target": row.change_target})
            return case_json(row)

    def list(self, scope: TenantScope, status: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        authorize(scope, "cases:read")
        with self.db.tenant_session(scope) as s:
            q = select(CaseRecordRow).where(
                CaseRecordRow.tenant_id == scope.tenant_id,
                CaseRecordRow.workspace_id == scope.workspace_id,
                CaseRecordRow.retain_until > now(),
            )
            if status:
                q = q.where(CaseRecordRow.status == status)
            rows = s.execute(q.order_by(CaseRecordRow.id.desc()).limit(min(limit, 500))).scalars().all()
            return [case_json(r) for r in rows]

    def consolidate(self, scope: TenantScope, min_cases: int = 2) -> dict[str, Any]:
        """Group recurring symptoms into draft proposals for human review; changes nothing else."""
        authorize(scope, "cases:consolidate")
        with self.db.tenant_session(scope) as s:
            rows = s.execute(
                select(CaseRecordRow).where(
                    CaseRecordRow.tenant_id == scope.tenant_id,
                    CaseRecordRow.workspace_id == scope.workspace_id,
                    CaseRecordRow.status.in_(("collected", "reproduced", "attributed")),
                    CaseRecordRow.retain_until > now(),
                )
            ).scalars()
            groups: dict[tuple[str, str], list[CaseRecordRow]] = {}
            for r in rows:
                groups.setdefault((r.task_bucket, r.symptom), []).append(r)
            drafts = [
                {
                    "status": "draft_for_review",
                    "task_bucket": b,
                    "symptom": sym,
                    "cases": sorted(r.id for r in rs),
                    "occurrences": sum(1 + r.duplicates for r in rs),
                    "root_causes": sorted({r.root_cause for r in rs if r.root_cause}),
                }
                for (b, sym), rs in sorted(groups.items())
                if sum(1 + r.duplicates for r in rs) >= min_cases
            ]
            self._audit(s, scope, "case.consolidated", scope.workspace_id, {"drafts": len(drafts)})
            return {"drafts": drafts}


def _code_ref(v: Any) -> str | None:
    if v is None:
        return None
    if not isinstance(v, str) or not re.fullmatch(r"[A-Za-z0-9_:\-]{1,80}", v):
        raise MemoryStoreError("CASE_FIELD_INVALID", "review_ref", 422)
    return v
