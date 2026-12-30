"""Tenants, workspaces, principals, roles and API keys.

API key format: ``ok.<tenant_id>.<prefix>.<secret>``. Only an HMAC-SHA256 of the secret is stored;
the plaintext is returned exactly once at creation. The tenant id in the key is not secret: it lets
authentication open a tenant-scoped (RLS) transaction before looking up the prefix.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from omniocr.domain.ids import TenantScope, new_id
from omniocr.storage.db import Database
from omniocr.storage.models import ApiKey, AuditEvent, Principal, Tenant, Workspace, WorkspaceMember
from omniocr.storage.repo import Repo

ROLES = {"admin", "operator", "reviewer", "viewer"}
CONTENT_ROLES = ROLES - {"admin"}  # workspace grants never carry tenant administration
PERMISSIONS: dict[str, set[str]] = {
    "jobs:create": {"operator"},
    "jobs:read": {"operator", "reviewer", "viewer"},
    "jobs:cancel": {"operator"},
    "reviews:read": {"reviewer", "operator", "viewer"},
    "reviews:write": {"reviewer"},
    "reviews:export": set(),
    "exports:create": {"operator", "reviewer"},
    "documents:delete": {"operator"},
    "evidence:sensitive": {"operator", "reviewer"},
    "trace:read": {"operator"},
    "keys:manage": set(),
    "schemas:read": {"operator", "reviewer", "viewer"},
    "schemas:write": {"operator"},
    "schemas:publish": set(),
    "graph:read": {"operator", "reviewer", "viewer"},
    "graph:write": {"reviewer"},
    "evidence:read": {"operator", "reviewer"},
    "reviews:assign": {"operator"},
    "documents:hold": set(),
    "audit:read": set(),
    "lifecycle:admin": set(),
    "workspaces:read": {"operator", "reviewer", "viewer"},
    "workspaces:admin": set(),
    "sso:link": set(),
    "memory:read": {"operator", "reviewer"},
    "memory:propose": {"operator", "reviewer"},
    "memory:approve": set(),
    "skills:read": {"operator", "reviewer", "viewer"},
    "skills:author": {"operator"},
    "skills:approve": set(),
    "skills:admin": set(),
    "cases:read": {"operator", "reviewer"},
    "cases:write": {"operator", "reviewer"},
    "cases:approve": set(),
    "cases:consolidate": set(),
    "benchmarks:read": {"operator", "reviewer", "viewer"},
    "benchmarks:import": set(),
}


class AuthError(PermissionError):
    pass


def authorize(scope: TenantScope, permission: str) -> None:
    allowed = PERMISSIONS.get(permission)
    if allowed is None:
        raise AuthError(f"unknown permission {permission}")
    if "admin" in scope.roles or allowed & scope.roles:
        return
    raise AuthError("forbidden")


def _pepper() -> bytes:
    return os.environ.get("OMNIOCR_KEY_PEPPER", "dev-only-pepper-not-for-production").encode()


def _hash(secret: str) -> str:
    return hmac.new(_pepper(), secret.encode(), hashlib.sha256).hexdigest()


@dataclass(frozen=True)
class Bootstrap:
    tenant_id: str
    workspace_id: str
    principal_id: str
    api_key: str


class IdentityService:
    def __init__(self, db: Database) -> None:
        self.db = db

    def bootstrap(
        self,
        tenant_name: str,
        roles: set[str] | None = None,
        *,
        save_key: Callable[[str], None] | None = None,
    ) -> Bootstrap:
        tenant_id, ws_id, pr_id = new_id("ten"), new_id("ws"), new_id("pr")
        scope = TenantScope(tenant_id, ws_id, pr_id, frozenset(roles or {"admin"}))
        with self.db.tenant_session(scope) as s:
            s.add(Tenant(id=tenant_id, tenant_id=tenant_id, name=tenant_name))
            s.flush()
            s.add(Workspace(id=ws_id, tenant_id=tenant_id, name="default"))
            s.flush()
            s.add(
                Principal(
                    id=pr_id,
                    tenant_id=tenant_id,
                    workspace_id=ws_id,
                    kind="user",
                    display_name=f"{tenant_name}-admin",
                    roles=sorted(scope.roles),
                )
            )
            s.flush()
            key = self._new_key(Repo(s, scope), pr_id, ttl=None)
            if save_key is not None:
                save_key(key)
        return Bootstrap(tenant_id, ws_id, pr_id, key)

    def create_principal(self, scope: TenantScope, name: str, roles: set[str], kind: str = "user") -> str:
        authorize(scope, "keys:manage")
        if not roles <= ROLES:
            raise ValueError(f"unknown roles {roles - ROLES}")
        pid = new_id("pr")
        with self.db.tenant_session(scope) as s:
            Repo(s, scope).add(
                Principal(
                    id=pid,
                    tenant_id=scope.tenant_id,
                    workspace_id=scope.workspace_id,
                    kind=kind,
                    display_name=name,
                    roles=sorted(roles),
                )
            )
            _audit(s, scope, "principal.create", pid)
        return pid

    def set_roles(self, scope: TenantScope, principal_id: str, roles: set[str]) -> None:
        """Takes effect on the principal's next request: every request re-reads roles (FR-38.5)."""
        authorize(scope, "keys:manage")
        if not roles <= ROLES:
            raise ValueError(f"unknown roles {roles - ROLES}")
        with self.db.tenant_session(scope) as s:
            pr = Repo(s, scope).get(Principal, principal_id)
            if pr is None:
                raise AuthError("unknown principal")
            pr.roles = sorted(roles)
            _audit(s, scope, "principal.roles", principal_id)

    def create_api_key(self, scope: TenantScope, principal_id: str, ttl: timedelta | None = None) -> str:
        authorize(scope, "keys:manage")
        with self.db.tenant_session(scope) as s:
            repo = Repo(s, scope)
            if repo.get(Principal, principal_id) is None:
                raise AuthError("unknown principal")
            key = self._new_key(repo, principal_id, ttl)
            _audit(s, scope, "apikey.create", principal_id)
            return key

    def _new_key(
        self,
        repo: Repo,
        principal_id: str,
        ttl: timedelta | None,
        rotated_from: str | None = None,
        workspace_id: str | None = None,
    ) -> str:
        prefix = secrets.token_hex(8)
        secret = secrets.token_urlsafe(32)
        expires = datetime.now(UTC) + ttl if ttl else None
        repo.s.add(
            ApiKey(
                id=new_id("key"),
                tenant_id=repo.scope.tenant_id,
                principal_id=principal_id,
                prefix=prefix,
                key_hash=_hash(secret),
                expires_at=expires,
                rotated_from=rotated_from,
                bound_workspace_id=workspace_id,
            )
        )
        repo.s.flush()
        return f"ok.{repo.scope.tenant_id}.{prefix}.{secret}"

    def rotate(self, scope: TenantScope, plaintext: str, grace: timedelta = timedelta(0)) -> str:
        authorize(scope, "keys:manage")
        with self.db.tenant_session(scope) as s:
            old = _key_for(s, scope, plaintext)
            now = datetime.now(UTC)
            if old.revoked_at is not None or (old.expires_at is not None and _aware(old.expires_at) <= now):
                raise AuthError("unknown, revoked or expired key")
            if grace:
                old.expires_at = now + grace
            else:
                old.revoked_at = now
            new = self._new_key(
                Repo(s, scope),
                old.principal_id,
                None,
                rotated_from=old.id,
                workspace_id=old.bound_workspace_id,
            )
            _audit(s, scope, "apikey.rotate", old.id)
            return new

    def revoke(self, scope: TenantScope, plaintext: str) -> None:
        authorize(scope, "keys:manage")
        with self.db.tenant_session(scope) as s:
            key = _key_for(s, scope, plaintext)
            key.revoked_at = datetime.now(UTC)
            _audit(s, scope, "apikey.revoke", key.id)

    def authenticate(self, plaintext: str) -> TenantScope:
        tenant_id, prefix, secret = _parse(plaintext)
        probe = TenantScope(tenant_id, "", "", frozenset())
        with self.db.tenant_session(probe) as s:
            key = s.execute(
                select(ApiKey).where(ApiKey.tenant_id == tenant_id, ApiKey.prefix == prefix)
            ).scalar_one_or_none()
            if key is None or not hmac.compare_digest(key.key_hash, _hash(secret)):
                raise AuthError("invalid credentials")
            now = datetime.now(UTC)
            if key.revoked_at is not None or (key.expires_at is not None and _aware(key.expires_at) <= now):
                raise AuthError("invalid credentials")
            pr = s.execute(
                select(Principal).where(Principal.tenant_id == tenant_id, Principal.id == key.principal_id)
            ).scalar_one()
            if pr.disabled:
                raise AuthError("invalid credentials")
            resolved = resolve_grant(s, pr, key.bound_workspace_id)
            if resolved is None:
                raise AuthError("invalid credentials")
            return TenantScope(tenant_id, resolved[0], pr.id, resolved[1], key.id)

    def credential_active(self, scope: TenantScope) -> bool:
        """True while the API key behind ``scope`` is unrevoked, unexpired and its principal enabled."""
        if scope.credential_id is None:
            return False
        with self.db.tenant_session(scope) as s:
            key = s.execute(
                select(ApiKey).where(ApiKey.tenant_id == scope.tenant_id, ApiKey.id == scope.credential_id)
            ).scalar_one_or_none()
            if key is None or key.revoked_at is not None or key.principal_id != scope.principal_id:
                return False
            if key.expires_at is not None and _aware(key.expires_at) <= datetime.now(UTC):
                return False
            pr = s.execute(
                select(Principal).where(
                    Principal.tenant_id == scope.tenant_id, Principal.id == key.principal_id
                )
            ).scalar_one_or_none()
            if pr is None or pr.disabled:
                return False
            resolved = resolve_grant(s, pr, key.bound_workspace_id)
            return resolved is not None and resolved[0] == scope.workspace_id and scope.roles <= resolved[1]


def resolve_grant(s: Session, pr: Principal, workspace_id: str | None) -> tuple[str, frozenset[str]] | None:
    """Workspace and roles a credential acts with, re-read on every request: the home workspace with the
    principal's roles, or another workspace with an unrevoked membership's content roles."""
    if workspace_id is None or workspace_id == pr.workspace_id:
        return pr.workspace_id, frozenset(pr.roles)
    m = s.execute(
        select(WorkspaceMember).where(
            WorkspaceMember.tenant_id == pr.tenant_id,
            WorkspaceMember.workspace_id == workspace_id,
            WorkspaceMember.principal_id == pr.id,
            WorkspaceMember.revoked_at.is_(None),
        )
    ).scalar_one_or_none()
    if m is None:
        return None
    return workspace_id, frozenset(m.roles or []) & CONTENT_ROLES


def _key_for(s: Session, scope: TenantScope, plaintext: str) -> ApiKey:
    """Resolve a full credential (tenant, prefix and secret all checked) inside ``scope``'s tenant."""
    tenant_id, prefix, secret = _parse(plaintext)
    if tenant_id != scope.tenant_id:
        raise AuthError("unknown key")
    key = s.execute(
        select(ApiKey).where(ApiKey.tenant_id == scope.tenant_id, ApiKey.prefix == prefix)
    ).scalar_one_or_none()
    if key is None or not hmac.compare_digest(key.key_hash, _hash(secret)):
        raise AuthError("unknown key")
    return key


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _parse(plaintext: str) -> tuple[str, str, str]:
    parts = plaintext.split(".")
    if len(parts) != 4 or parts[0] != "ok" or not all(parts[1:]):
        raise AuthError("invalid credentials")
    return parts[1], parts[2], parts[3]


def _audit(s: Session, scope: TenantScope, action: str, target: str) -> None:
    s.add(
        AuditEvent(
            id=new_id("aud"),
            tenant_id=scope.tenant_id,
            actor=scope.principal_id,
            action=action,
            target=target,
            scope_workspace_id=scope.workspace_id or None,
        )
    )
