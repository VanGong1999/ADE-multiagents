"""Workspace administration (FR-22.1-22.3): workspaces, memberships, workspace-bound keys, versioned
policy within tenant ceilings, and workspace audit reads.

Tenant administration is a home-workspace ``admin`` role. Memberships only ever carry content roles, so
a workspace-bound key can never administer the tenant, and nobody edits their own grants. Every request
re-resolves the credential (``resolve_grant``), so revoking a membership or key applies immediately.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from omniocr.config import Profile
from omniocr.domain.ids import TenantScope, new_id
from omniocr.identity.service import CONTENT_ROLES, AuthError, IdentityService, authorize
from omniocr.storage.db import Database
from omniocr.storage.models import ApiKey, AuditEvent, Principal, Workspace, WorkspaceMember
from omniocr.storage.repo import Repo

SLUG = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$")
POLICY_KEYS = ("max_active_jobs", "max_pages_per_job", "retention_days")


class WorkspaceError(Exception):
    def __init__(self, code: str, detail: str = "", status: int = 409) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail
        self.status = status


@dataclass(frozen=True)
class Ceilings:
    max_active_jobs: int
    max_pages_per_job: int
    retention_days: int = 3650

    @staticmethod
    def of(profile: Profile) -> Ceilings:
        return Ceilings(profile.concurrency.max_active_jobs_per_tenant, profile.limits.max_pages)

    def defaults(self) -> dict[str, Any]:
        return {
            "max_active_jobs": self.max_active_jobs,
            "max_pages_per_job": self.max_pages_per_job,
            "retention_days": None,
        }


def effective_policy(ws: Workspace, ceilings: Ceilings) -> dict[str, Any]:
    """Stored values clipped to the current ceilings (a lowered tenant ceiling wins immediately)."""
    pol = {**ceilings.defaults(), **(ws.policy or {})}
    pol["max_active_jobs"] = min(int(pol["max_active_jobs"]), ceilings.max_active_jobs)
    pol["max_pages_per_job"] = min(int(pol["max_pages_per_job"]), ceilings.max_pages_per_job)
    return pol


def policy_etag(ws: Workspace) -> str:
    return f"wsp-{ws.id}-v{ws.policy_version}"


def member_etag(m: WorkspaceMember) -> str:
    return f"wsm-{m.id}-v{m.version}"


def _now() -> datetime:
    return datetime.now(UTC)


def _audit(
    s: Session, scope: TenantScope, action: str, target: str, ws_id: str, data: dict[str, Any]
) -> None:
    s.add(
        AuditEvent(
            id=new_id("aud"),
            tenant_id=scope.tenant_id,
            actor=scope.principal_id,
            action=action,
            target=target[:120],
            data=data,
            scope_workspace_id=ws_id,
        )
    )


def _roles(roles: list[str]) -> list[str]:
    bad = set(roles) - CONTENT_ROLES
    if bad or not roles:
        raise WorkspaceError(
            "INVALID_ROLES", f"workspace roles must be a non-empty subset of {sorted(CONTENT_ROLES)}", 422
        )
    return sorted(set(roles))


class WorkspaceService:
    def __init__(self, db: Database, profile: Profile) -> None:
        self.db = db
        self.profile = profile
        self.ids = IdentityService(db)

    @property
    def ceilings(self) -> Ceilings:
        return Ceilings.of(self.profile)

    # ------------------------------------------------------------ helpers

    def _ws(self, s: Session, scope: TenantScope, ws_id: str) -> Workspace:
        ws = s.execute(
            select(Workspace).where(Workspace.tenant_id == scope.tenant_id, Workspace.id == ws_id)
        ).scalar_one_or_none()
        if ws is None:
            raise WorkspaceError("NOT_FOUND", "workspace", 404)
        return ws

    def _visible(self, s: Session, scope: TenantScope, ws_id: str) -> Workspace:
        """Tenant admins see every workspace; others only the one their credential acts in."""
        ws = self._ws(s, scope, ws_id)
        if "admin" in scope.roles or ws.id == scope.workspace_id:
            return ws
        raise WorkspaceError("NOT_FOUND", "workspace", 404)

    def view(self, ws: Workspace) -> dict[str, Any]:
        return {
            "id": ws.id,
            "name": ws.name,
            "slug": ws.slug,
            "policy": effective_policy(ws, self.ceilings),
            "policy_version": ws.policy_version,
            "created_at": ws.created_at.isoformat(),
        }

    # ------------------------------------------------------------ workspaces

    def list_workspaces(self, scope: TenantScope, limit: int, after: str | None) -> dict[str, Any]:
        authorize(scope, "workspaces:read")
        with self.db.tenant_session(scope) as s:
            stmt = select(Workspace).where(Workspace.tenant_id == scope.tenant_id).order_by(Workspace.id)
            if "admin" not in scope.roles:
                stmt = stmt.where(Workspace.id == scope.workspace_id)
            if after:
                stmt = stmt.where(Workspace.id > after)
            rows = list(s.execute(stmt.limit(limit + 1)).scalars())
            more = len(rows) > limit
            rows = rows[:limit]
            return {"workspaces": [self.view(w) for w in rows], "next_cursor": rows[-1].id if more else None}

    def create(self, scope: TenantScope, name: str, slug: str) -> dict[str, Any]:
        authorize(scope, "workspaces:admin")
        if not SLUG.match(slug):
            raise WorkspaceError("INVALID_SLUG", "lowercase letters, digits and inner hyphens", 422)
        with self.db.tenant_session(scope) as s:
            ws = Workspace(
                id=new_id("ws"),
                tenant_id=scope.tenant_id,
                name=name[:200],
                slug=slug,
                policy=self.ceilings.defaults(),
                policy_version=1,
            )
            s.add(ws)
            try:
                s.flush()
            except IntegrityError as exc:
                raise WorkspaceError("SLUG_TAKEN", slug) from exc
            _audit(s, scope, "workspace.create", ws.id, ws.id, {"slug": slug})
            return self.view(ws)

    # ------------------------------------------------------------ members

    def _member_view(self, m: WorkspaceMember) -> dict[str, Any]:
        return {
            "id": m.id,
            "principal_id": m.principal_id,
            "roles": list(m.roles or []),
            "version": m.version,
            "granted_by": m.granted_by,
            "created_at": m.created_at.isoformat(),
            "revoked_at": m.revoked_at.isoformat() if m.revoked_at else None,
            "etag": member_etag(m),
        }

    def members(self, scope: TenantScope, ws_id: str) -> dict[str, Any]:
        authorize(scope, "workspaces:admin")
        with self.db.tenant_session(scope) as s:
            ws = self._ws(s, scope, ws_id)
            rows = s.execute(
                select(WorkspaceMember)
                .where(WorkspaceMember.tenant_id == scope.tenant_id, WorkspaceMember.workspace_id == ws.id)
                .order_by(WorkspaceMember.created_at, WorkspaceMember.id)
            ).scalars()
            home = s.execute(
                select(Principal).where(
                    Principal.tenant_id == scope.tenant_id, Principal.workspace_id == ws.id
                )
            ).scalars()
            return {
                "workspace_id": ws.id,
                "home_principals": [
                    {"principal_id": p.id, "roles": list(p.roles or []), "disabled": p.disabled} for p in home
                ],
                "members": [self._member_view(m) for m in rows],
            }

    def grant(self, scope: TenantScope, ws_id: str, principal_id: str, roles: list[str]) -> dict[str, Any]:
        authorize(scope, "workspaces:admin")
        clean = _roles(roles)
        if principal_id == scope.principal_id:
            raise WorkspaceError("SELF_GRANT", "administrators cannot change their own grants", 403)
        with self.db.tenant_session(scope) as s:
            ws = self._ws(s, scope, ws_id)
            pr = s.execute(
                select(Principal).where(Principal.tenant_id == scope.tenant_id, Principal.id == principal_id)
            ).scalar_one_or_none()
            if pr is None or pr.disabled:
                raise WorkspaceError("UNKNOWN_PRINCIPAL", principal_id, 422)
            if pr.workspace_id == ws.id:
                raise WorkspaceError("HOME_WORKSPACE", "change home roles through the principal", 409)
            m = s.execute(
                select(WorkspaceMember).where(
                    WorkspaceMember.tenant_id == scope.tenant_id,
                    WorkspaceMember.workspace_id == ws.id,
                    WorkspaceMember.principal_id == pr.id,
                )
            ).scalar_one_or_none()
            if m is not None and m.revoked_at is None:
                raise WorkspaceError("ALREADY_MEMBER", "update the membership instead", 409)
            if m is None:
                m = WorkspaceMember(
                    id=new_id("wsm"),
                    tenant_id=scope.tenant_id,
                    workspace_id=ws.id,
                    principal_id=pr.id,
                    roles=clean,
                    version=1,
                    granted_by=scope.principal_id,
                )
                s.add(m)
            else:
                m.roles, m.revoked_at, m.version = clean, None, m.version + 1
                m.granted_by = scope.principal_id
            s.flush()
            _audit(s, scope, "member.grant", m.id, ws.id, {"principal_id": pr.id, "roles": clean})
            return self._member_view(m)

    def _member(self, s: Session, scope: TenantScope, ws_id: str, member_id: str) -> WorkspaceMember:
        m = s.execute(
            select(WorkspaceMember).where(
                WorkspaceMember.tenant_id == scope.tenant_id,
                WorkspaceMember.workspace_id == ws_id,
                WorkspaceMember.id == member_id,
            )
        ).scalar_one_or_none()
        if m is None:
            raise WorkspaceError("NOT_FOUND", "member", 404)
        return m

    def update_member(
        self, scope: TenantScope, ws_id: str, member_id: str, roles: list[str], if_match: str | None
    ) -> dict[str, Any]:
        authorize(scope, "workspaces:admin")
        clean = _roles(roles)
        with self.db.tenant_session(scope) as s:
            m = self._member(s, scope, ws_id, member_id)
            if m.principal_id == scope.principal_id:
                raise WorkspaceError("SELF_GRANT", "administrators cannot change their own grants", 403)
            if if_match is None or if_match.strip('"') != member_etag(m):
                raise WorkspaceError("PRECONDITION_FAILED", "If-Match must carry the member ETag", 412)
            if m.revoked_at is not None:
                raise WorkspaceError("MEMBER_REVOKED", member_id)
            before = list(m.roles or [])
            m.roles, m.version = clean, m.version + 1
            s.flush()
            _audit(s, scope, "member.update", m.id, ws_id, {"before": before, "after": clean})
            return self._member_view(m)

    def revoke_member(self, scope: TenantScope, ws_id: str, member_id: str) -> dict[str, Any]:
        authorize(scope, "workspaces:admin")
        with self.db.tenant_session(scope) as s:
            m = self._member(s, scope, ws_id, member_id)
            if m.principal_id == scope.principal_id:
                raise WorkspaceError("SELF_GRANT", "administrators cannot change their own grants", 403)
            if m.revoked_at is None:
                m.revoked_at, m.version = _now(), m.version + 1
                _audit(s, scope, "member.revoke", m.id, ws_id, {"principal_id": m.principal_id})
            s.flush()
            return self._member_view(m)

    # ------------------------------------------------------------ keys

    def keys(self, scope: TenantScope, ws_id: str) -> dict[str, Any]:
        authorize(scope, "keys:manage")
        with self.db.tenant_session(scope) as s:
            ws = self._ws(s, scope, ws_id)
            home = {
                p.id
                for p in s.execute(
                    select(Principal).where(
                        Principal.tenant_id == scope.tenant_id, Principal.workspace_id == ws.id
                    )
                ).scalars()
            }
            rows = s.execute(
                select(ApiKey)
                .where(
                    ApiKey.tenant_id == scope.tenant_id,
                    or_(
                        ApiKey.bound_workspace_id == ws.id,
                        and_(ApiKey.bound_workspace_id.is_(None), ApiKey.principal_id.in_(home or {""})),
                    ),
                )
                .order_by(ApiKey.created_at, ApiKey.id)
            ).scalars()
            return {
                "workspace_id": ws.id,
                "keys": [
                    {
                        "id": k.id,
                        "principal_id": k.principal_id,
                        "masked": f"ok.{k.tenant_id}.{k.prefix}.****",
                        "created_at": k.created_at.isoformat(),
                        "expires_at": k.expires_at.isoformat() if k.expires_at else None,
                        "revoked_at": k.revoked_at.isoformat() if k.revoked_at else None,
                        "bound": k.bound_workspace_id is not None,
                    }
                    for k in rows
                ],
            }

    def mint_key(
        self, scope: TenantScope, ws_id: str, principal_id: str, ttl_s: int | None
    ) -> dict[str, Any]:
        authorize(scope, "keys:manage")
        with self.db.tenant_session(scope) as s:
            ws = self._ws(s, scope, ws_id)
            pr = s.execute(
                select(Principal).where(Principal.tenant_id == scope.tenant_id, Principal.id == principal_id)
            ).scalar_one_or_none()
            if pr is None or pr.disabled:
                raise WorkspaceError("UNKNOWN_PRINCIPAL", principal_id, 422)
            if pr.workspace_id != ws.id:
                member = s.execute(
                    select(WorkspaceMember).where(
                        WorkspaceMember.tenant_id == scope.tenant_id,
                        WorkspaceMember.workspace_id == ws.id,
                        WorkspaceMember.principal_id == pr.id,
                        WorkspaceMember.revoked_at.is_(None),
                    )
                ).scalar_one_or_none()
                if member is None:
                    raise WorkspaceError("NOT_A_MEMBER", "grant membership before minting a key", 409)
            key = self.ids._new_key(
                Repo(s, scope),
                pr.id,
                timedelta(seconds=ttl_s) if ttl_s else None,
                workspace_id=None if pr.workspace_id == ws.id else ws.id,
            )
            prefix = key.split(".")[2]
            row = s.execute(select(ApiKey).where(ApiKey.prefix == prefix)).scalar_one()
            _audit(s, scope, "apikey.create", row.id, ws.id, {"principal_id": pr.id})
            return {
                "id": row.id,
                "api_key": key,
                "shown_once": True,
                "principal_id": pr.id,
                "workspace_id": ws.id,
            }

    def revoke_key(self, scope: TenantScope, ws_id: str, key_id: str) -> None:
        """Idempotent: revoking an already-revoked key succeeds without changing its revocation time."""
        authorize(scope, "keys:manage")
        with self.db.tenant_session(scope) as s:
            ws = self._ws(s, scope, ws_id)
            k = s.execute(
                select(ApiKey).where(ApiKey.tenant_id == scope.tenant_id, ApiKey.id == key_id)
            ).scalar_one_or_none()
            if k is None:
                raise WorkspaceError("NOT_FOUND", "key", 404)
            home = s.execute(
                select(Principal.workspace_id).where(
                    Principal.tenant_id == scope.tenant_id, Principal.id == k.principal_id
                )
            ).scalar_one()
            if (k.bound_workspace_id or home) != ws.id:
                raise WorkspaceError("NOT_FOUND", "key", 404)
            if k.revoked_at is None:
                k.revoked_at = _now()
                _audit(s, scope, "apikey.revoke", k.id, ws.id, {})

    # ------------------------------------------------------------ policy

    def policy(self, scope: TenantScope, ws_id: str) -> dict[str, Any]:
        authorize(scope, "workspaces:read")
        with self.db.tenant_session(scope) as s:
            ws = self._visible(s, scope, ws_id)
            c = self.ceilings
            return {
                "workspace_id": ws.id,
                "version": ws.policy_version,
                "policy": effective_policy(ws, c),
                "ceilings": {
                    "max_active_jobs": c.max_active_jobs,
                    "max_pages_per_job": c.max_pages_per_job,
                    "retention_days": c.retention_days,
                },
                "etag": policy_etag(ws),
            }

    def update_policy(
        self, scope: TenantScope, ws_id: str, changes: dict[str, Any], if_match: str | None
    ) -> dict[str, Any]:
        authorize(scope, "workspaces:admin")
        unknown = set(changes) - set(POLICY_KEYS)
        if unknown:
            raise WorkspaceError("INVALID_POLICY", f"unknown keys {sorted(unknown)}", 422)
        c = self.ceilings
        limits = {
            "max_active_jobs": c.max_active_jobs,
            "max_pages_per_job": c.max_pages_per_job,
            "retention_days": c.retention_days,
        }
        for k, v in changes.items():
            if v is None and k == "retention_days":
                continue
            if not isinstance(v, int) or isinstance(v, bool) or not 1 <= v <= limits[k]:
                raise WorkspaceError("POLICY_ABOVE_CEILING", f"{k} must be 1..{limits[k]}", 422)
        with self.db.tenant_session(scope) as s:
            ws = self._ws(s, scope, ws_id)
            if if_match is None or if_match.strip('"') != policy_etag(ws):
                raise WorkspaceError("PRECONDITION_FAILED", "If-Match must carry the policy ETag", 412)
            before = effective_policy(ws, c)
            ws.policy = {**c.defaults(), **(ws.policy or {}), **changes}
            ws.policy_version += 1
            s.flush()
            _audit(
                s,
                scope,
                "workspace.policy",
                ws.id,
                ws.id,
                {"version": ws.policy_version, "before": before, "after": effective_policy(ws, c)},
            )
        return self.policy(scope, ws_id)

    # ------------------------------------------------------------ audit

    def audit_events(
        self,
        scope: TenantScope,
        ws_id: str,
        limit: int,
        cursor: tuple[datetime, str] | None,
        action: str | None,
    ) -> tuple[list[AuditEvent], bool]:
        authorize(scope, "audit:read")
        with self.db.tenant_session(scope) as s:
            ws = self._ws(s, scope, ws_id)
            stmt = (
                select(AuditEvent)
                .where(AuditEvent.tenant_id == scope.tenant_id, AuditEvent.scope_workspace_id == ws.id)
                .order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
            )
            if action:
                stmt = stmt.where(AuditEvent.action == action)
            if cursor:
                t, i = cursor
                stmt = stmt.where(
                    or_(AuditEvent.created_at < t, and_(AuditEvent.created_at == t, AuditEvent.id < i))
                )
            rows = list(s.execute(stmt.limit(limit + 1)).scalars())
            s.expunge_all()
        return rows[:limit], len(rows) > limit


def active_jobs_in_workspace(s: Session, tenant_id: str, workspace_id: str, states: Any) -> int:
    from omniocr.storage.models import Job

    return int(
        s.execute(
            select(func.count())
            .select_from(Job)
            .where(Job.tenant_id == tenant_id, Job.workspace_id == workspace_id, Job.status.in_(states))
        ).scalar_one()
    )


__all__ = ["AuthError", "WorkspaceError", "WorkspaceService", "effective_policy", "active_jobs_in_workspace"]
