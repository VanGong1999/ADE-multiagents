"""Schema registry (FR-16.2): drafts, immutable published versions, archive, diff preview and job pinning.

Publishing compares against the latest published version of the same name; a breaking diff needs an
explicit ``allow_breaking`` acknowledgement and is recorded with the version. Jobs pin a full snapshot
(name, version, digest, document), so later versions never change how an earlier job is read."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select

from omniocr.domain.ids import TenantScope, new_id
from omniocr.identity.service import authorize
from omniocr.schema.compat import Diff, diff
from omniocr.schema.compiler import CompiledSchema, compile_schema
from omniocr.schema.templates import TEMPLATES
from omniocr.storage.db import Database
from omniocr.storage.models import AuditEvent, SchemaVersion, utcnow
from omniocr.storage.repo import Repo

NAME = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
MAX_VERSIONS = 500


class RegistryError(ValueError):
    def __init__(self, code: str, detail: str = "", data: dict[str, Any] | None = None) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail
        self.data = data or {}


@dataclass(frozen=True)
class SchemaRef:
    name: str
    version: int | None = None  # None = latest published


def view(row: SchemaVersion, with_document: bool = True) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": row.id,
        "name": row.name,
        "version": row.version,
        "status": row.status,
        "digest": row.digest,
        "origin": row.origin or {},
        "diff": row.diff,
        "created_by": row.created_by,
        "created_at": row.created_at.isoformat(),
        "published_by": row.published_by,
        "published_at": row.published_at.isoformat() if row.published_at else None,
    }
    if with_document:
        out["document"] = row.document
    return out


class SchemaRegistry:
    def __init__(self, db: Database) -> None:
        self.db = db

    # ------------------------------------------------------------ drafts

    def create_draft(
        self, scope: TenantScope, name: str, document: dict[str, Any], origin: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        authorize(scope, "schemas:write")
        if not NAME.fullmatch(name):
            raise RegistryError("INVALID_NAME", "schema names match [a-z][a-z0-9_]{0,63}")
        compiled = compile_schema(document)
        with self.db.tenant_session(scope) as s:
            repo = Repo(s, scope)
            latest = s.execute(
                select(func.max(SchemaVersion.version)).where(
                    SchemaVersion.tenant_id == scope.tenant_id,
                    SchemaVersion.workspace_id == scope.workspace_id,
                    SchemaVersion.name == name,
                )
            ).scalar_one_or_none()
            version = (latest or 0) + 1
            if version > MAX_VERSIONS:
                raise RegistryError("TOO_MANY_VERSIONS", name)
            row = repo.add(
                SchemaVersion(
                    id=new_id("sch"),
                    tenant_id=scope.tenant_id,
                    workspace_id=scope.workspace_id,
                    name=name,
                    version=version,
                    status="draft",
                    digest=compiled.digest,
                    document=document,
                    origin=origin or {"kind": "manual"},
                    created_by=scope.principal_id,
                )
            )
            s.flush()
            return view(row)

    def create_from_template(self, scope: TenantScope, name: str, template: str) -> dict[str, Any]:
        if template not in TEMPLATES:
            raise RegistryError("UNKNOWN_TEMPLATE", template)
        return self.create_draft(scope, name, TEMPLATES[template], {"kind": "template", "template": template})

    def update_draft(
        self, scope: TenantScope, schema_id: str, document: dict[str, Any], if_match: str | None
    ) -> dict[str, Any]:
        authorize(scope, "schemas:write")
        compiled = compile_schema(document)
        with self.db.tenant_session(scope) as s:
            row = Repo(s, scope).get_for_update(SchemaVersion, schema_id)
            if row is None:
                raise RegistryError("NOT_FOUND", schema_id)
            if row.status != "draft":
                raise RegistryError("IMMUTABLE", f"{row.name} v{row.version} is {row.status}")
            if if_match is None or if_match.strip('"') != row.digest:
                raise RegistryError("PRECONDITION_FAILED", "If-Match must carry the current draft digest")
            row.document = document
            row.digest = compiled.digest
            row.updated_at = utcnow()
            s.flush()
            return view(row)

    # ------------------------------------------------------------ lifecycle

    def preview(self, scope: TenantScope, schema_id: str) -> dict[str, Any]:
        """Compatibility diff against the latest published version of the same name (FR-16.2)."""
        authorize(scope, "schemas:read")
        with self.db.tenant_session(scope) as s:
            row = Repo(s, scope).get(SchemaVersion, schema_id)
            if row is None:
                raise RegistryError("NOT_FOUND", schema_id)
            base = self._latest_published(s, scope, row.name, exclude=row.id)
            d = self._diff(base, row)
            return {
                "against": None if base is None else {"id": base.id, "version": base.version},
                **d.to_json(),
            }

    def publish(self, scope: TenantScope, schema_id: str, allow_breaking: bool = False) -> dict[str, Any]:
        authorize(scope, "schemas:publish")
        with self.db.tenant_session(scope) as s:
            repo = Repo(s, scope)
            row = repo.get_for_update(SchemaVersion, schema_id)
            if row is None:
                raise RegistryError("NOT_FOUND", schema_id)
            if row.status != "draft":
                raise RegistryError("IMMUTABLE", f"{row.name} v{row.version} is {row.status}")
            compiled = compile_schema(row.document)
            if compiled.digest != row.digest:
                raise RegistryError("DIGEST_MISMATCH", "stored digest does not match document")
            base = self._latest_published(s, scope, row.name, exclude=row.id)
            if base is not None and base.version > row.version:
                raise RegistryError("STALE_DRAFT", f"v{base.version} was published after this draft")
            d = self._diff(base, row)
            if d.breaking and not allow_breaking:
                raise RegistryError("BREAKING_CHANGE", "publish needs allow_breaking", d.to_json())
            row.status = "published"
            row.diff = {"against": base.version if base else None, **d.to_json()}
            row.published_by = scope.principal_id
            row.published_at = utcnow()
            row.updated_at = row.published_at
            s.add(
                AuditEvent(
                    id=new_id("aud"),
                    tenant_id=scope.tenant_id,
                    actor=scope.principal_id,
                    action="schema.publish",
                    target=f"{row.name}@{row.version}",
                    data={"digest": row.digest, "breaking": d.breaking, "allow_breaking": allow_breaking},
                )
            )
            s.flush()
            return view(row)

    def archive(self, scope: TenantScope, schema_id: str) -> dict[str, Any]:
        authorize(scope, "schemas:publish")
        with self.db.tenant_session(scope) as s:
            row = Repo(s, scope).get_for_update(SchemaVersion, schema_id)
            if row is None:
                raise RegistryError("NOT_FOUND", schema_id)
            if row.status != "published":
                raise RegistryError(
                    "INVALID_STATE", f"only published versions are archived, not {row.status}"
                )
            row.status = "archived"
            row.updated_at = utcnow()
            s.add(
                AuditEvent(
                    id=new_id("aud"),
                    tenant_id=scope.tenant_id,
                    actor=scope.principal_id,
                    action="schema.archive",
                    target=f"{row.name}@{row.version}",
                    data={"digest": row.digest},
                )
            )
            s.flush()
            return view(row)

    # ------------------------------------------------------------ reads

    def list(self, scope: TenantScope, name: str | None = None) -> list[dict[str, Any]]:
        authorize(scope, "schemas:read")
        with self.db.tenant_session(scope) as s:
            stmt = Repo(s, scope).select(SchemaVersion).order_by(SchemaVersion.name, SchemaVersion.version)
            if name:
                stmt = stmt.where(SchemaVersion.name == name)
            return [view(r, with_document=False) for r in s.execute(stmt.limit(1000)).scalars()]

    def get(self, scope: TenantScope, schema_id: str) -> dict[str, Any]:
        authorize(scope, "schemas:read")
        with self.db.tenant_session(scope) as s:
            row = Repo(s, scope).get(SchemaVersion, schema_id)
            if row is None:
                raise RegistryError("NOT_FOUND", schema_id)
            return view(row)

    def compare(self, scope: TenantScope, old_id: str, new_id_: str) -> dict[str, Any]:
        authorize(scope, "schemas:read")
        with self.db.tenant_session(scope) as s:
            repo = Repo(s, scope)
            a, b = repo.get(SchemaVersion, old_id), repo.get(SchemaVersion, new_id_)
            if a is None or b is None:
                raise RegistryError("NOT_FOUND", "schema version")
            return self._diff(a, b).to_json()

    def resolve_for_job(self, scope: TenantScope, spec: dict[str, Any]) -> dict[str, Any]:
        """Turn a job's ``schema`` option into a pinned snapshot. Only published versions are pinned by
        reference; inline documents and templates are compiled and pinned by digest."""
        if not isinstance(spec, dict) or (len(spec) != 1 and set(spec) != {"name", "version"}):
            raise RegistryError("INVALID_SCHEMA_OPTION", "use {name[,version]}, {template} or {inline}")
        if "template" in spec:
            t = spec["template"]
            if not isinstance(t, str) or t not in TEMPLATES:
                raise RegistryError("UNKNOWN_TEMPLATE", str(t))
            c = compile_schema(TEMPLATES[t])
            return {
                "source": "template",
                "name": t,
                "version": None,
                "digest": c.digest,
                "document": c.source,
            }
        if "inline" in spec:
            c = compile_schema(spec["inline"])
            return {
                "source": "inline",
                "name": None,
                "version": None,
                "digest": c.digest,
                "document": c.source,
            }
        if "name" not in spec:
            raise RegistryError("INVALID_SCHEMA_OPTION", "use {name[,version]}, {template} or {inline}")
        authorize(scope, "schemas:read")
        name, version = spec["name"], spec.get("version")
        if not isinstance(name, str) or (version is not None and type(version) is not int):
            raise RegistryError("INVALID_SCHEMA_OPTION", "name must be a string and version an integer")
        with self.db.tenant_session(scope) as s:
            if version is None:
                row = self._latest_published(s, scope, name)
            else:
                row = s.execute(
                    Repo(s, scope)
                    .select(SchemaVersion)
                    .where(SchemaVersion.name == name, SchemaVersion.version == version)
                ).scalar_one_or_none()
            if row is None or row.status != "published":
                raise RegistryError("SCHEMA_NOT_PUBLISHED", f"{name}@{version or 'latest'}")
            return {
                "source": "registry",
                "id": row.id,
                "name": row.name,
                "version": row.version,
                "digest": row.digest,
                "document": row.document,
            }

    # ------------------------------------------------------------ helpers

    @staticmethod
    def _latest_published(s: Any, scope: TenantScope, name: str, exclude: str | None = None) -> Any:
        stmt = (
            Repo(s, scope)
            .select(SchemaVersion)
            .where(SchemaVersion.name == name, SchemaVersion.status == "published")
        )
        if exclude:
            stmt = stmt.where(SchemaVersion.id != exclude)
        return s.execute(stmt.order_by(SchemaVersion.version.desc()).limit(1)).scalar_one_or_none()

    @staticmethod
    def _diff(base: SchemaVersion | None, row: SchemaVersion) -> Diff:
        new: CompiledSchema = compile_schema(row.document)
        if base is None:
            return Diff(())
        return diff(compile_schema(base.document), new)
