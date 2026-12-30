"""Skill release governance (FR-30.3) over the file catalog (FR-30.1/30.2).

``validated -> approved -> active -> deprecated``, plus ``revoked`` from any state and ``draft`` for a
version whose regression failed. Registration re-runs the publication contract check (schema, I/O refs,
pinned tool versions, unsafe text, digest), compares tools and budget with the last approved version
(a wider capability must be acknowledged by the approver) and executes the fixtures that have an
executable form against the base rules extractor; fixtures without one are listed as not executed rather
than counted as passing. The author never approves their own release. Activation swaps the workspace's
active reference in one transaction after re-checking the catalog digest and tool versions; rollback
re-activates the previous approved release under the same checks. Revocation removes the release from
every activation at once; the runner refuses it at the next selection and refuses to publish a result that
used it."""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from omniocr.agent_runtime.skills import SkillCatalog, SkillError, SkillMeta, validate_skill
from omniocr.domain.ids import TenantScope, new_id
from omniocr.identity.service import authorize
from omniocr.pipeline.queue import now
from omniocr.storage.db import Database
from omniocr.storage.models import AuditEvent, ContextManifestRow, Job, SkillActivation, SkillRelease

USABLE = ("approved", "active", "deprecated")


class SkillGovernanceError(Exception):
    def __init__(self, code: str, detail: str = "", status: int = 409) -> None:
        super().__init__(code)
        self.code, self.detail, self.status = code, detail, status


def run_fixtures(meta: SkillMeta) -> list[dict[str, Any]]:
    """Execute ``lines``/``expect`` fixtures with the base rules extractor on the skill's template."""
    from omniocr.extraction.engine import ExtractionEngine
    from omniocr.extraction.providers import ProposeEnv, RulesProvider
    from omniocr.extraction.synthetic import Builder, Table, page_artifacts
    from omniocr.schema.compiler import compile_schema
    from omniocr.schema.templates import TEMPLATES

    template = meta.manifest.triggers.get("schema_template")
    out: list[dict[str, Any]] = []
    env = ProposeEnv(TenantScope("ten_fixture", "ws_fixture", "pr_fixture", frozenset()), lambda b: "art_ctx")
    for p in sorted((meta.path / "fixtures").glob("*.json")):
        fx = json.loads(p.read_text(encoding="utf-8"))
        if not fx.get("synthetic"):
            out.append({"fixture": p.name, "executed": False, "passed": False, "detail": "NOT_SYNTHETIC"})
            continue
        if (
            not isinstance(template, str)
            or template not in TEMPLATES
            or "lines" not in fx
            or "expect" not in fx
        ):
            out.append({"fixture": p.name, "executed": False, "passed": None, "detail": "NO_EXECUTABLE_FORM"})
            continue
        lines: list[str | Table] = [str(x) for x in fx["lines"][:50]]
        rev = Builder([lines]).build()
        res = ExtractionEngine(compile_schema(TEMPLATES[template]), [RulesProvider()]).run(
            rev, page_artifacts(rev), env
        )
        got = {f["path"]: f["normalized"] for f in res.fields}
        wrong = {k: got.get(k) for k, v in fx["expect"].items() if got.get(k) != v}
        out.append({"fixture": p.name, "executed": True, "passed": not wrong, "detail": wrong or None})
    return out


def release_json(r: SkillRelease) -> dict[str, Any]:
    return {
        "id": r.id,
        "skill_id": r.skill_id,
        "version": r.version,
        "key": f"{r.skill_id}@{r.version}",
        "digest": r.digest,
        "status": r.status,
        "author": r.author,
        "approver": r.approver,
        "capability_expansion": r.capability_expansion,
        "validation": r.validation,
        "approved_at": r.approved_at.isoformat() if r.approved_at else None,
        "revoked_at": r.revoked_at.isoformat() if r.revoked_at else None,
        "revoke_reason": r.revoke_reason,
    }


def revoked_keys(s: Session, tenant_id: str) -> set[str]:
    rows = s.execute(
        select(SkillRelease.skill_id, SkillRelease.version).where(
            SkillRelease.tenant_id == tenant_id, SkillRelease.revoked_at.is_not(None)
        )
    ).all()
    return {f"{sid}@{v}" for sid, v in rows}


def active_pins(s: Session, tenant_id: str, workspace_id: str) -> dict[str, int]:
    rows = s.execute(
        select(SkillActivation.skill_id, SkillActivation.version).where(
            SkillActivation.tenant_id == tenant_id, SkillActivation.workspace_id == workspace_id
        )
    ).all()
    return {sid: v for sid, v in rows}


class SkillReleaseService:
    def __init__(self, db: Database, catalog: SkillCatalog) -> None:
        self.db = db
        self.catalog = catalog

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

    def _release(self, s: Session, scope: TenantScope, release_id: str, lock: bool = False) -> SkillRelease:
        q = select(SkillRelease).where(
            SkillRelease.tenant_id == scope.tenant_id, SkillRelease.id == release_id
        )
        row = s.execute(q.with_for_update() if lock else q).scalar_one_or_none()
        if row is None:
            raise SkillGovernanceError("NOT_FOUND", release_id, 404)
        return row

    def _recheck(self, row: SkillRelease) -> SkillMeta:
        """The catalog body must still be the one that was validated, with its pinned tools registered."""
        meta = self.catalog.skills.get(f"{row.skill_id}@{row.version}")
        if meta is None:
            raise SkillGovernanceError("SKILL_UNAVAILABLE", f"{row.skill_id}@{row.version} left the catalog")
        try:
            m = validate_skill(meta.path)
        except SkillError as exc:
            raise SkillGovernanceError("DEPENDENCY_CHECK_FAILED", exc.code) from exc
        if m.content_digest != row.digest:
            raise SkillGovernanceError("DIGEST_CHANGED", "the skill body changed after validation")
        return meta

    def register(self, scope: TenantScope, skill_id: str, version: int) -> dict[str, Any]:
        authorize(scope, "skills:author")
        key = f"{skill_id}@{version}"
        meta = self.catalog.skills.get(key)
        if meta is None:
            code = self.catalog.rejected.get(f"{skill_id}/v{version}")
            raise SkillGovernanceError(
                "SKILL_INVALID" if code else "NOT_FOUND", code or key, 422 if code else 404
            )
        m = meta.manifest
        with self.db.tenant_session(scope) as s:
            existing = s.execute(
                select(SkillRelease).where(
                    SkillRelease.tenant_id == scope.tenant_id,
                    SkillRelease.skill_id == skill_id,
                    SkillRelease.version == version,
                )
            ).scalar_one_or_none()
            if existing is not None:
                return release_json(existing) | {"replayed": True}
            prev = s.execute(
                select(SkillRelease)
                .where(
                    SkillRelease.tenant_id == scope.tenant_id,
                    SkillRelease.skill_id == skill_id,
                    SkillRelease.status.in_(USABLE),
                    SkillRelease.version < version,
                )
                .order_by(SkillRelease.version.desc())
                .limit(1)
            ).scalar_one_or_none()
            prev_meta = self.catalog.skills.get(f"{skill_id}@{prev.version}") if prev else None
            added_tools = sorted(
                m.tool_names() - (prev_meta.manifest.tool_names() if prev_meta else frozenset())
            )
            budget_up = bool(
                prev_meta
                and any(
                    getattr(m.budget, k) > getattr(prev_meta.manifest.budget, k)
                    for k in ("max_tool_calls", "max_provider_calls", "max_context_bytes")
                )
            )
            fixtures = run_fixtures(meta)
            failed = [f["fixture"] for f in fixtures if f["executed"] and not f["passed"]]
            validation = {
                "contract": "passed",
                "digest": m.content_digest,
                "tools": sorted(m.allowed_tool_refs),
                "budget": m.budget.model_dump(),
                "previous": prev_meta.manifest.key if prev_meta else None,
                "added_tools": added_tools if prev_meta else [],
                "budget_increase": budget_up,
                "fixtures": fixtures,
                "fixtures_executed": sum(1 for f in fixtures if f["executed"]),
                "regression_failed": failed,
            }
            row = SkillRelease(
                id=new_id("skr"),
                tenant_id=scope.tenant_id,
                skill_id=skill_id,
                version=version,
                digest=m.content_digest,
                status="draft" if failed else "validated",
                author=scope.principal_id,
                validation=validation,
                capability_expansion=bool(prev_meta and (added_tools or budget_up)),
            )
            s.add(row)
            self._audit(s, scope, "skill.registered", row.id, {"key": key, "status": row.status})
            s.flush()
            return release_json(row)

    def approve(
        self, scope: TenantScope, release_id: str, acknowledge_expansion: bool = False
    ) -> dict[str, Any]:
        authorize(scope, "skills:approve")
        with self.db.tenant_session(scope) as s:
            row = self._release(s, scope, release_id, lock=True)
            if row.status != "validated":
                raise SkillGovernanceError("INVALID_TRANSITION", f"{row.status} -> approved")
            if row.author == scope.principal_id:
                raise SkillGovernanceError(
                    "SELF_APPROVAL", "the author cannot approve their own release", 403
                )
            if row.capability_expansion and not acknowledge_expansion:
                raise SkillGovernanceError(
                    "EXPANSION_NOT_ACKNOWLEDGED",
                    "this version widens tools or budget; acknowledge it explicitly",
                )
            self._recheck(row)
            row.status, row.approver, row.approved_at = "approved", scope.principal_id, now()
            self._audit(s, scope, "skill.approved", row.id, {"expansion": row.capability_expansion})
            return release_json(row)

    def _activate(self, s: Session, scope: TenantScope, row: SkillRelease, action: str) -> dict[str, Any]:
        self._recheck(row)
        cur = s.execute(
            select(SkillActivation)
            .where(
                SkillActivation.tenant_id == scope.tenant_id,
                SkillActivation.workspace_id == scope.workspace_id,
                SkillActivation.skill_id == row.skill_id,
            )
            .with_for_update()
        ).scalar_one_or_none()
        previous = cur.release_id if cur else None
        if cur is None:
            cur = SkillActivation(
                id=new_id("ska"),
                tenant_id=scope.tenant_id,
                workspace_id=scope.workspace_id,
                skill_id=row.skill_id,
                release_id=row.id,
                version=row.version,
                activated_by=scope.principal_id,
            )
            s.add(cur)
        elif cur.release_id != row.id:
            cur.previous_release_id, cur.release_id, cur.version = cur.release_id, row.id, row.version
            cur.activated_by, cur.activated_at, cur.revision = scope.principal_id, now(), cur.revision + 1
        row.status = "active"
        if previous and previous != row.id:
            old = self._release(s, scope, previous)
            still = s.execute(
                select(SkillActivation.id).where(
                    SkillActivation.tenant_id == scope.tenant_id, SkillActivation.release_id == old.id
                )
            ).first()
            if old.status == "active" and still is None:
                old.status = "deprecated"
        self._audit(s, scope, action, row.id, {"previous": previous})
        s.flush()
        return {
            "workspace_id": scope.workspace_id,
            "skill_id": row.skill_id,
            "active": release_json(row),
            "previous_release_id": cur.previous_release_id,
            "revision": cur.revision,
        }

    def activate(self, scope: TenantScope, release_id: str) -> dict[str, Any]:
        authorize(scope, "skills:admin")
        with self.db.tenant_session(scope) as s:
            row = self._release(s, scope, release_id, lock=True)
            if row.status not in USABLE or row.revoked_at is not None:
                raise SkillGovernanceError("NOT_APPROVED", f"release is {row.status}")
            return self._activate(s, scope, row, "skill.activated")

    def rollback(self, scope: TenantScope, skill_id: str) -> dict[str, Any]:
        authorize(scope, "skills:admin")
        with self.db.tenant_session(scope) as s:
            cur = s.execute(
                select(SkillActivation).where(
                    SkillActivation.tenant_id == scope.tenant_id,
                    SkillActivation.workspace_id == scope.workspace_id,
                    SkillActivation.skill_id == skill_id,
                )
            ).scalar_one_or_none()
            if cur is None or cur.previous_release_id is None:
                raise SkillGovernanceError("NO_PREVIOUS_RELEASE", skill_id)
            prev = self._release(s, scope, cur.previous_release_id, lock=True)
            if prev.status not in USABLE or prev.revoked_at is not None:
                raise SkillGovernanceError("PREVIOUS_NOT_USABLE", f"previous release is {prev.status}")
            return self._activate(s, scope, prev, "skill.rolled_back")

    def revoke(self, scope: TenantScope, release_id: str, reason: str) -> dict[str, Any]:
        authorize(scope, "skills:admin")
        if not 3 <= len(reason) <= 200:
            raise SkillGovernanceError("REASON_REQUIRED", "3-200 characters", 422)
        with self.db.tenant_session(scope) as s:
            row = self._release(s, scope, release_id, lock=True)
            if row.revoked_at is None:
                row.status, row.revoked_at, row.revoke_reason = "revoked", now(), reason
                for a in s.execute(
                    select(SkillActivation).where(
                        SkillActivation.tenant_id == scope.tenant_id, SkillActivation.release_id == row.id
                    )
                ).scalars():
                    s.delete(a)
                self._audit(s, scope, "skill.revoked", row.id, {"reason": reason})
            return release_json(row)

    # ------------------------------------------------------------------ workbench (FR-30.5)

    def overview(self, scope: TenantScope) -> dict[str, Any]:
        authorize(scope, "skills:read")
        admin_view = "admin" in scope.roles
        with self.db.tenant_session(scope) as s:
            releases = {
                (r.skill_id, r.version): r
                for r in s.execute(
                    select(SkillRelease).where(SkillRelease.tenant_id == scope.tenant_id)
                ).scalars()
            }
            active = active_pins(s, scope.tenant_id, scope.workspace_id)
            running = select(Job.id).where(
                Job.tenant_id == scope.tenant_id,
                Job.workspace_id == scope.workspace_id,
                Job.status == "running",
            )
            used = s.execute(
                select(ContextManifestRow.job_id, ContextManifestRow.manifest)
                .where(
                    ContextManifestRow.tenant_id == scope.tenant_id, ContextManifestRow.job_id.in_(running)
                )
                .limit(2000)
            ).all()
            jobs_by_key: dict[str, set[str]] = {}
            for job_id, man in used:
                for d in (man or {}).get("skill_digests", []):
                    jobs_by_key.setdefault(str(d).split(":", 1)[0], set()).add(job_id)
            in_flight = {k: len(v) for k, v in jobs_by_key.items()}
        out = []
        for key, meta in sorted(self.catalog.skills.items()):
            m = meta.manifest
            rel = releases.get((m.skill_id, m.version))
            item: dict[str, Any] = {
                "key": key,
                "skill_id": m.skill_id,
                "version": m.version,
                "active_in_workspace": active.get(m.skill_id) == m.version,
                "release_status": rel.status if rel else "unregistered",
                "triggers": dict(m.triggers),
                "in_flight_jobs": in_flight.get(key, 0),
            }
            if admin_view:
                item |= {
                    "allowed_tools": sorted(m.allowed_tool_refs),
                    "budget": m.budget.model_dump(),
                    "digest": m.content_digest,
                    "release": release_json(rel) if rel else None,
                }
            out.append(item)
        rejected = sorted(self.catalog.rejected.items()) if admin_view else []
        return {"skills": out, "rejected": [{"path": p, "code": c} for p, c in rejected]}


def job_context(db: Database, scope: TenantScope, job_id: str) -> dict[str, Any]:
    """Daily-workbench view (FR-30.5): which skill and memory this run used, why, and what was refused."""
    from omniocr.storage.models import RevisionRow

    authorize(scope, "jobs:read")
    with db.tenant_session(scope) as s:
        job = s.execute(
            select(Job).where(
                Job.tenant_id == scope.tenant_id, Job.workspace_id == scope.workspace_id, Job.id == job_id
            )
        ).scalar_one_or_none()
        if job is None:
            raise SkillGovernanceError("NOT_FOUND", job_id, 404)
        manifests = s.execute(
            select(ContextManifestRow.manifest).where(
                ContextManifestRow.tenant_id == scope.tenant_id, ContextManifestRow.job_id == job.id
            )
        ).scalars()
        skills, memory = set(), set()
        for m in manifests:
            skills.update((m or {}).get("skill_digests", []))
            memory.update((m or {}).get("memory_entry_ids", []))
        ir = s.execute(
            select(RevisionRow.ir).where(
                RevisionRow.tenant_id == scope.tenant_id, RevisionRow.job_id == job.id
            )
        ).scalar_one_or_none()
    ext = ((ir or {}).get("extraction") or {}) if isinstance(ir, dict) else {}
    sel, mem = ext.get("skill") or {}, ext.get("memory") or {}
    return {
        "job_id": job.id,
        "skill": {
            "used": sorted(skills),
            "selected": sel.get("skill"),
            "candidates": sel.get("candidates", []),
            "reasons": sel.get("reasons", []),
            "tools": sel.get("tools", []),
            "locale": sel.get("locale"),
        },
        "memory": {
            "mode": mem.get("mode"),
            "used": sorted(memory),
            "applied": mem.get("applied", []),
            "refused": mem.get("refused", []),
            "excluded": mem.get("excluded", []),
            "fallback": mem.get("fallback"),
        },
    }
