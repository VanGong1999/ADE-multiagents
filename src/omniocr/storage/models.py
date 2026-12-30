"""Relational metadata. Every tenant-owned row carries tenant_id; child rows reference parents
through composite (tenant_id, id) foreign keys so a row can never point into another tenant."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    MetaData,
    String,
    UniqueConstraint,
    false,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, query_expression

NAMING = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING)
    type_annotation_map = {dict[str, Any]: JSON, list[Any]: JSON}


def _ts() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class Tenant(Base):
    __tablename__ = "tenants"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), nullable=False, unique=True)
    name: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = _ts()


class Workspace(Base):
    __tablename__ = "workspaces"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), nullable=False)
    name: Mapped[str] = mapped_column(String(200))
    slug: Mapped[str | None] = mapped_column(String(64))
    policy: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    policy_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    created_at: Mapped[datetime] = _ts()
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "slug"),
        ForeignKeyConstraint(["tenant_id"], ["tenants.tenant_id"]),
    )


class WorkspaceMember(Base):
    """A grant of roles in a workspace other than the principal's home workspace (FR-22.1/22.2)."""

    __tablename__ = "workspace_members"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), nullable=False)
    workspace_id: Mapped[str] = mapped_column(String(40), nullable=False)
    principal_id: Mapped[str] = mapped_column(String(40), nullable=False)
    roles: Mapped[list[Any]] = mapped_column(JSON, default=list)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    granted_by: Mapped[str] = mapped_column(String(40), nullable=False)
    created_at: Mapped[datetime] = _ts()
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        UniqueConstraint("tenant_id", "workspace_id", "principal_id"),
        ForeignKeyConstraint(["tenant_id", "workspace_id"], ["workspaces.tenant_id", "workspaces.id"]),
        ForeignKeyConstraint(["tenant_id", "principal_id"], ["principals.tenant_id", "principals.id"]),
    )


class Principal(Base):
    __tablename__ = "principals"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), nullable=False)
    workspace_id: Mapped[str] = mapped_column(String(40), nullable=False)
    kind: Mapped[str] = mapped_column(String(16))
    display_name: Mapped[str] = mapped_column(String(200))
    roles: Mapped[list[Any]] = mapped_column(JSON, default=list)
    disabled: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = _ts()
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        ForeignKeyConstraint(["tenant_id", "workspace_id"], ["workspaces.tenant_id", "workspaces.id"]),
    )


class ApiKey(Base):
    __tablename__ = "api_keys"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), nullable=False)
    principal_id: Mapped[str] = mapped_column(String(40), nullable=False)
    prefix: Mapped[str] = mapped_column(String(24), nullable=False, unique=True)
    key_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = _ts()
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    rotated_from: Mapped[str | None] = mapped_column(String(40))
    bound_workspace_id: Mapped[str | None] = mapped_column(String(40))  # None: the principal's home
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "principal_id"], ["principals.tenant_id", "principals.id"]),
    )


class Artifact(Base):
    __tablename__ = "artifacts"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), nullable=False)
    workspace_id: Mapped[str] = mapped_column(String(40), nullable=False)
    kind: Mapped[str] = mapped_column(String(24))
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    media_type: Mapped[str] = mapped_column(String(100))
    storage_key: Mapped[str] = mapped_column(String(300))
    job_id: Mapped[str | None] = mapped_column(String(40))
    visible: Mapped[bool] = mapped_column(Boolean, default=False)
    parent_artifact_id: Mapped[str | None] = mapped_column(String(40))
    data_class: Mapped[str] = mapped_column(String(24), nullable=False, server_default="unclassified")
    tombstoned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    purged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _ts()
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        ForeignKeyConstraint(["tenant_id", "workspace_id"], ["workspaces.tenant_id", "workspaces.id"]),
        Index("ix_artifacts_tenant_sha", "tenant_id", "sha256"),
    )


class Document(Base):
    __tablename__ = "documents"
    batch_id: Mapped[str | None] = mapped_column(String(40))
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), nullable=False)
    workspace_id: Mapped[str] = mapped_column(String(40), nullable=False)
    source_artifact_id: Mapped[str] = mapped_column(String(40), nullable=False)
    filename: Mapped[str] = mapped_column(String(300))
    media_type: Mapped[str] = mapped_column(String(100))
    sha256: Mapped[str] = mapped_column(String(64))
    page_count: Mapped[int | None] = mapped_column(Integer)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    legal_hold: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=false(), default=False)
    hold_reason: Mapped[str | None] = mapped_column(String(200))
    purged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _ts()
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        ForeignKeyConstraint(["tenant_id", "workspace_id"], ["workspaces.tenant_id", "workspaces.id"]),
        Index("ix_documents_batch", "tenant_id", "workspace_id", "batch_id"),
        ForeignKeyConstraint(["tenant_id", "source_artifact_id"], ["artifacts.tenant_id", "artifacts.id"]),
    )


class Job(Base):
    __tablename__ = "jobs"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), nullable=False)
    workspace_id: Mapped[str] = mapped_column(String(40), nullable=False)
    document_id: Mapped[str] = mapped_column(String(40), nullable=False)
    created_by: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    profile: Mapped[str] = mapped_column(String(40))
    idempotency_key: Mapped[str] = mapped_column(String(200), nullable=False)
    request_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    plan_revision_id: Mapped[str | None] = mapped_column(String(40))
    budget_units: Mapped[int] = mapped_column(Integer)
    deadline_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(String(64))
    result_revision: Mapped[int | None] = mapped_column(Integer)
    cancel_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    authorization_epoch: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1", default=1)
    version: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = _ts()
    updated_at: Mapped[datetime] = _ts()
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        Index("ix_jobs_document_time", "document_id", "created_at", "id"),
        UniqueConstraint("tenant_id", "workspace_id", "idempotency_key"),
        ForeignKeyConstraint(["tenant_id", "workspace_id"], ["workspaces.tenant_id", "workspaces.id"]),
        ForeignKeyConstraint(["tenant_id", "document_id"], ["documents.tenant_id", "documents.id"]),
    )


def _job_fk() -> ForeignKeyConstraint:
    return ForeignKeyConstraint(["tenant_id", "job_id"], ["jobs.tenant_id", "jobs.id"])


class PageRow(Base):
    __tablename__ = "pages"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), nullable=False)
    job_id: Mapped[str] = mapped_column(String(40), nullable=False)
    page_index: Mapped[int] = mapped_column(Integer)
    outcome: Mapped[str | None] = mapped_column(String(16))
    failure_reason: Mapped[str | None] = mapped_column(String(200))
    render_artifact_id: Mapped[str | None] = mapped_column(String(40))
    width_px: Mapped[int | None] = mapped_column(Integer)
    height_px: Mapped[int | None] = mapped_column(Integer)
    render_dpi: Mapped[int | None] = mapped_column(Integer)
    page_class: Mapped[str | None] = mapped_column(String(16))
    printed_label: Mapped[str | None] = mapped_column(String(64))
    content_class: Mapped[str | None] = mapped_column(String(16))
    render_meta: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    render_source_sha256: Mapped[str | None] = mapped_column(String(64))
    checkpointed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (UniqueConstraint("job_id", "page_index"), _job_fk())


class WorkItem(Base):
    __tablename__ = "work_items"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), nullable=False)
    job_id: Mapped[str] = mapped_column(String(40), nullable=False)
    node_id: Mapped[str] = mapped_column(String(80), nullable=False)
    stage: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    max_attempts: Mapped[int] = mapped_column(Integer, default=2)
    lease_owner: Mapped[str | None] = mapped_column(String(80))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_epoch: Mapped[int] = mapped_column(Integer, default=0)
    available_at: Mapped[datetime] = _ts()
    depends_on: Mapped[list[Any]] = mapped_column(JSON, default=list)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    error_code: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = _ts()
    updated_at: Mapped[datetime] = _ts()
    __table_args__ = (
        UniqueConstraint("job_id", "node_id", "attempt"),
        _job_fk(),
        Index("ix_work_items_ready", "status", "available_at"),
    )


class JobEvent(Base):
    __tablename__ = "job_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(40), nullable=False)
    job_id: Mapped[str] = mapped_column(String(40), nullable=False)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(String(40))
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = _ts()
    __table_args__ = (UniqueConstraint("job_id", "seq"), _job_fk())


class Outbox(Base):
    __tablename__ = "outbox"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), nullable=False)
    job_id: Mapped[str] = mapped_column(String(40), nullable=False)
    effect_key: Mapped[str] = mapped_column(String(200), nullable=False, unique=True)
    kind: Mapped[str] = mapped_column(String(40))
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(16), default="pending")
    created_at: Mapped[datetime] = _ts()
    dispatched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (_job_fk(),)


class BudgetEntry(Base):
    __tablename__ = "budget_ledger"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), nullable=False)
    job_id: Mapped[str] = mapped_column(String(40), nullable=False)
    entry_kind: Mapped[str] = mapped_column(String(16))
    units: Mapped[int] = mapped_column(Integer)
    ref: Mapped[str] = mapped_column(String(120))
    created_at: Mapped[datetime] = _ts()
    __table_args__ = (UniqueConstraint("job_id", "entry_kind", "ref"), _job_fk())


class CandidateRow(Base):
    __tablename__ = "candidates"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), nullable=False)
    job_id: Mapped[str] = mapped_column(String(40), nullable=False)
    page_index: Mapped[int] = mapped_column(Integer)
    engine_id: Mapped[str] = mapped_column(String(40))
    attempt_id: Mapped[str] = mapped_column(String(40))
    data: Mapped[dict[str, Any]] = mapped_column(JSON)
    purged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _ts()
    __table_args__ = (_job_fk(),)


class RevisionRow(Base):
    __tablename__ = "revisions"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), nullable=False)
    workspace_id: Mapped[str] = mapped_column(String(40), nullable=False)
    document_id: Mapped[str] = mapped_column(String(40), nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    job_id: Mapped[str | None] = mapped_column(String(40))
    ir: Mapped[dict[str, Any]] = mapped_column(JSON)
    ir_sha256: Mapped[str] = mapped_column(String(64))
    purged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _ts()
    __table_args__ = (
        UniqueConstraint("tenant_id", "document_id", "revision"),
        ForeignKeyConstraint(["tenant_id", "document_id"], ["documents.tenant_id", "documents.id"]),
    )


class ReviewItem(Base):
    __tablename__ = "review_items"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), nullable=False)
    workspace_id: Mapped[str] = mapped_column(String(40), nullable=False)
    job_id: Mapped[str] = mapped_column(String(40), nullable=False)
    document_id: Mapped[str] = mapped_column(String(40), nullable=False)
    revision: Mapped[int] = mapped_column(Integer)
    atom_id: Mapped[str | None] = mapped_column(String(80))
    reason_codes: Mapped[list[Any]] = mapped_column(JSON, default=list)
    number_index: Mapped[str | None] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(32))
    target: Mapped[str | None] = mapped_column(String(240))
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    assigned_to: Mapped[str | None] = mapped_column(String(40))
    claim_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _ts()
    __table_args__ = (_job_fk(),)


class EvidenceReceiptRow(Base):
    """FR-37.3: what one principal actually read for one review item (handles + digests, no text)."""

    __tablename__ = "evidence_receipts"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), nullable=False)
    workspace_id: Mapped[str] = mapped_column(String(40), nullable=False)
    principal_id: Mapped[str] = mapped_column(String(40), nullable=False)
    document_id: Mapped[str] = mapped_column(String(40), nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    review_item_id: Mapped[str | None] = mapped_column(String(40))
    item_version: Mapped[int | None] = mapped_column(Integer)
    digest: Mapped[str] = mapped_column(String(64), nullable=False)
    handles: Mapped[list[Any]] = mapped_column(JSON, nullable=False)
    coverage: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    purged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _ts()


class ReviewDecisionRow(Base):
    """FR-38.5: append-only human decisions, each bound to one item version and document revision."""

    __tablename__ = "review_decisions"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), nullable=False)
    workspace_id: Mapped[str] = mapped_column(String(40), nullable=False)
    review_item_id: Mapped[str] = mapped_column(String(40), nullable=False)
    document_id: Mapped[str] = mapped_column(String(40), nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    item_version: Mapped[int] = mapped_column(Integer, nullable=False)
    decision: Mapped[str] = mapped_column(String(16), nullable=False)
    target: Mapped[str | None] = mapped_column(String(240))
    value: Mapped[Any] = mapped_column(JSON)
    note: Mapped[str | None] = mapped_column(String(500))
    decided_by: Mapped[str] = mapped_column(String(40), nullable=False)
    receipt_id: Mapped[str] = mapped_column(String(40), nullable=False)
    invalidated: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    # final: takes effect; proposal: first of two people; approval: second person agreed (takes effect);
    # disagreement: second person differed, the item reopens; arbitration: a third person decided after a
    # disagreement (takes effect)
    stage: Mapped[str] = mapped_column(String(16), nullable=False, default="final", server_default="final")
    request_key: Mapped[str | None] = mapped_column(String(80))
    purged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _ts()
    __table_args__ = (UniqueConstraint("tenant_id", "review_item_id", "item_version"),)


class ExportRow(Base):
    __tablename__ = "exports"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), nullable=False)
    workspace_id: Mapped[str] = mapped_column(String(40), nullable=False)
    job_id: Mapped[str] = mapped_column(String(40), nullable=False)
    document_id: Mapped[str] = mapped_column(String(40), nullable=False)
    revision: Mapped[int] = mapped_column(Integer)
    # The existing unique key includes the format. Version cached renderers
    # without altering earlier exports, review sequences or the external format.
    cache_format: Mapped[str] = mapped_column("format", String(24))

    @property
    def format(self) -> str:
        base = self.cache_format.removesuffix("_r1")
        return {
            "searchable_pdf_u1": "searchable_pdf",
            "searchable_pdf_u2": "searchable_pdf",
            "xlsx_u2": "xlsx",
            "xlsx_u3": "xlsx",
            "jsonl_u2": "jsonl",
        }.get(base, base)

    artifact_id: Mapped[str] = mapped_column(String(40))
    manifest: Mapped[dict[str, Any]] = mapped_column(JSON)
    review_seq: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    created_at: Mapped[datetime] = _ts()
    __table_args__ = (UniqueConstraint("tenant_id", "job_id", "revision", "format", "review_seq"), _job_fk())


class PlanRevisionRow(Base):
    __tablename__ = "plan_revisions"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), nullable=False)
    job_id: Mapped[str] = mapped_column(String(40), nullable=False)
    revision: Mapped[int] = mapped_column(Integer)
    plan: Mapped[dict[str, Any]] = mapped_column(JSON)
    digest: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = _ts()
    __table_args__ = (UniqueConstraint("job_id", "revision"), _job_fk())


class ToolCall(Base):
    __tablename__ = "tool_calls"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), nullable=False)
    job_id: Mapped[str] = mapped_column(String(40), nullable=False)
    node_id: Mapped[str] = mapped_column(String(80))
    agent_id: Mapped[str] = mapped_column(String(80))
    tool: Mapped[str] = mapped_column(String(80))
    decision: Mapped[str] = mapped_column(String(8))
    reason: Mapped[str] = mapped_column(String(200))
    args_digest: Mapped[str] = mapped_column(String(64))
    requested_by: Mapped[str] = mapped_column(String(24))
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    call_key: Mapped[str | None] = mapped_column(String(200))
    outcome: Mapped[str | None] = mapped_column(String(24))
    billable_units: Mapped[int | None] = mapped_column(Integer)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = _ts()
    __table_args__ = (_job_fk(),)


class ContextManifestRow(Base):
    __tablename__ = "context_manifests"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), nullable=False)
    job_id: Mapped[str] = mapped_column(String(40), nullable=False)
    node_id: Mapped[str] = mapped_column(String(80))
    manifest: Mapped[dict[str, Any]] = mapped_column(JSON)
    digest: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = _ts()
    __table_args__ = (_job_fk(),)


class Invocation(Base):
    """FR-28.3/FR-38.4 invocation ledger: one row per attempt of one logical effect. The intent is
    durable before the effect; an uncertain remote delivery is never resent automatically."""

    __tablename__ = "invocations"
    # Bound by the owning job at receipt read time, not a duplicate storage column.
    receipt_workspace: Mapped[str | None] = query_expression()
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), nullable=False)
    job_id: Mapped[str] = mapped_column(String(40), nullable=False)
    work_item_id: Mapped[str] = mapped_column(String(40), nullable=False)
    node_id: Mapped[str] = mapped_column(String(80), nullable=False)
    attempt: Mapped[int] = mapped_column(Integer, nullable=False)
    work_key: Mapped[str] = mapped_column(String(64), nullable=False)
    request_fp: Mapped[str] = mapped_column(String(64), nullable=False)
    tool: Mapped[str] = mapped_column(String(80), nullable=False)
    provider: Mapped[str] = mapped_column(String(80), nullable=False)
    delivery: Mapped[str] = mapped_column(String(8), nullable=False)
    state: Mapped[str] = mapped_column(String(20), nullable=False)
    reason: Mapped[str | None] = mapped_column(String(120))
    wire_digest: Mapped[str | None] = mapped_column(String(64))
    materialized: Mapped[list[Any]] = mapped_column(JSON, default=list)
    result_artifact_id: Mapped[str | None] = mapped_column(String(40))
    billable_units: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = _ts()
    updated_at: Mapped[datetime] = _ts()
    __table_args__ = (UniqueConstraint("job_id", "work_key", "attempt"), _job_fk())


class GraphRevisionRow(Base):
    """FR-18 relation graph for one document revision. Append-only: a review edit writes the next graph
    revision with ``parent_graph_revision`` set; rows are never updated or deleted (database triggers)."""

    __tablename__ = "graph_revisions"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), nullable=False)
    workspace_id: Mapped[str] = mapped_column(String(40), nullable=False)
    document_id: Mapped[str] = mapped_column(String(40), nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    graph_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    parent_graph_revision: Mapped[int | None] = mapped_column(Integer)
    builder: Mapped[str] = mapped_column(String(40), nullable=False)
    digest: Mapped[str] = mapped_column(String(64), nullable=False)
    graph: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    report: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_by: Mapped[str] = mapped_column(String(40), nullable=False)
    purged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _ts()
    __table_args__ = (
        UniqueConstraint("tenant_id", "document_id", "revision", "graph_revision"),
        ForeignKeyConstraint(
            ["tenant_id", "document_id", "revision"],
            ["revisions.tenant_id", "revisions.document_id", "revisions.revision"],
        ),
    )


class SchemaVersion(Base):
    """FR-16.2 schema registry. A version is editable only as a draft; once published its document and
    digest are frozen (also enforced by a database trigger). Jobs pin a snapshot of the document."""

    __tablename__ = "schemas"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), nullable=False)
    workspace_id: Mapped[str] = mapped_column(String(40), nullable=False)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(12), nullable=False)  # draft | published | archived
    digest: Mapped[str] = mapped_column(String(64), nullable=False)
    document: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    origin: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # how the draft was made
    diff: Mapped[dict[str, Any] | None] = mapped_column(JSON)  # against the previous published version
    created_by: Mapped[str] = mapped_column(String(40), nullable=False)
    created_at: Mapped[datetime] = _ts()
    updated_at: Mapped[datetime] = _ts()
    published_by: Mapped[str | None] = mapped_column(String(40))
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        UniqueConstraint("tenant_id", "workspace_id", "name", "version"),
        ForeignKeyConstraint(["tenant_id", "workspace_id"], ["workspaces.tenant_id", "workspaces.id"]),
    )


class AuditEvent(Base):
    __tablename__ = "audit_events"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), nullable=False)
    actor: Mapped[str] = mapped_column(String(80))
    action: Mapped[str] = mapped_column(String(80))
    target: Mapped[str] = mapped_column(String(120))
    data: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    scope_workspace_id: Mapped[str | None] = mapped_column(String(40))
    created_at: Mapped[datetime] = _ts()


class OidcIdentity(Base):
    """Server-side account link: (issuer, subject) -> principal. Email claims never grant access."""

    __tablename__ = "oidc_identities"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), nullable=False)
    issuer: Mapped[str] = mapped_column(String(300), nullable=False)
    subject: Mapped[str] = mapped_column(String(255), nullable=False)
    principal_id: Mapped[str] = mapped_column(String(40), nullable=False)
    linked_by: Mapped[str] = mapped_column(String(40), nullable=False)
    created_at: Mapped[datetime] = _ts()
    __table_args__ = (
        UniqueConstraint("tenant_id", "issuer", "subject"),
        ForeignKeyConstraint(["tenant_id", "principal_id"], ["principals.tenant_id", "principals.id"]),
    )


class OidcLoginState(Base):
    __tablename__ = "oidc_login_states"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)  # sha256 of the state value
    tenant_id: Mapped[str] = mapped_column(String(40), nullable=False)
    browser_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    nonce_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    code_verifier: Mapped[str] = mapped_column(String(128), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _ts()


class SsoSession(Base):
    __tablename__ = "sso_sessions"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), nullable=False)
    principal_id: Mapped[str] = mapped_column(String(40), nullable=False)
    secret_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    csrf_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    issuer: Mapped[str] = mapped_column(String(300), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _ts()
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "principal_id"], ["principals.tenant_id", "principals.id"]),
    )


class EgressQuota(Base):
    """System-level egress call quota per approval window; deliberately not tenant-scoped."""

    __tablename__ = "egress_quota"
    approval_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_at: Mapped[datetime] = _ts()


class MemoryEntryRow(Base):
    """Curated long-term memory (FR-29.2): one revision of a typed, approved-before-use entry."""

    __tablename__ = "memory_entries"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), nullable=False)
    workspace_id: Mapped[str] = mapped_column(String(40), nullable=False)
    entry_key: Mapped[str] = mapped_column(String(40), nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    origin: Mapped[str] = mapped_column(String(8), nullable=False)
    trust_tier: Mapped[str] = mapped_column(String(16), nullable=False)
    applicability: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    value: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    content_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    source_refs: Mapped[list[Any]] = mapped_column(JSON, default=list)
    source_fingerprints: Mapped[list[Any]] = mapped_column(JSON, default=list)
    created_by: Mapped[str] = mapped_column(String(80), nullable=False)
    reviewed_by: Mapped[str | None] = mapped_column(String(80))
    conflict_with: Mapped[str | None] = mapped_column(String(40))
    supersedes: Mapped[str | None] = mapped_column(String(40))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    superseded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoke_reason: Mapped[str | None] = mapped_column(String(40))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _ts()
    __table_args__ = (
        UniqueConstraint("tenant_id", "entry_key", "revision"),
        Index("ix_memory_entries_scope", "tenant_id", "workspace_id", "kind", "status"),
    )


class MemorySource(Base):
    """Which documents an entry was learned from, so deletion can invalidate dependents (FR-29.4)."""

    __tablename__ = "memory_sources"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), nullable=False)
    entry_id: Mapped[str] = mapped_column(String(40), nullable=False)
    document_id: Mapped[str] = mapped_column(String(40), nullable=False)
    __table_args__ = (Index("ix_memory_sources_doc", "tenant_id", "document_id"),)


class SkillRelease(Base):
    """Governed release of one catalog skill version for a tenant (FR-30.3)."""

    __tablename__ = "skill_releases"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), nullable=False)
    skill_id: Mapped[str] = mapped_column(String(64), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    digest: Mapped[str] = mapped_column(String(80), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    author: Mapped[str] = mapped_column(String(40), nullable=False)
    approver: Mapped[str | None] = mapped_column(String(40))
    validation: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    capability_expansion: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = _ts()
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoke_reason: Mapped[str | None] = mapped_column(String(200))
    __table_args__ = (UniqueConstraint("tenant_id", "skill_id", "version"),)


class SkillActivation(Base):
    """The active release of a skill in one workspace; replaced atomically (FR-30.3)."""

    __tablename__ = "skill_activations"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), nullable=False)
    workspace_id: Mapped[str] = mapped_column(String(40), nullable=False)
    skill_id: Mapped[str] = mapped_column(String(64), nullable=False)
    release_id: Mapped[str] = mapped_column(String(40), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    previous_release_id: Mapped[str | None] = mapped_column(String(40))
    activated_by: Mapped[str] = mapped_column(String(40), nullable=False)
    activated_at: Mapped[datetime] = _ts()
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    __table_args__ = (UniqueConstraint("tenant_id", "workspace_id", "skill_id"),)


class CaseRecordRow(Base):
    """Experience case (FR-30.4): a reproduced defect that may become a fixture and a reviewed proposal."""

    __tablename__ = "case_records"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), nullable=False)
    workspace_id: Mapped[str] = mapped_column(String(40), nullable=False)
    task_bucket: Mapped[str] = mapped_column(String(64), nullable=False)
    source_kind: Mapped[str] = mapped_column(String(24), nullable=False)
    source_group: Mapped[str] = mapped_column(String(64), nullable=False)
    trace_ref: Mapped[str | None] = mapped_column(String(80))
    symptom: Mapped[str] = mapped_column(String(64), nullable=False)
    root_cause: Mapped[str | None] = mapped_column(String(64))
    evidence_version: Mapped[str | None] = mapped_column(String(80))
    expected_behavior: Mapped[str | None] = mapped_column(String(300))
    candidate_fix: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    change_target: Mapped[str] = mapped_column(String(16), nullable=False, default="product")
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    review_ref: Mapped[str | None] = mapped_column(String(80))
    fixture_ref: Mapped[str | None] = mapped_column(String(120))
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    duplicates: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_by: Mapped[str] = mapped_column(String(80), nullable=False)
    reviewed_by: Mapped[str | None] = mapped_column(String(80))
    retain_until: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    history: Mapped[list[Any]] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = _ts()
    __table_args__ = (UniqueConstraint("tenant_id", "workspace_id", "fingerprint"),)


class KillSwitch(Base):
    """Operator stop control (FR-25.2); system-level, read on every dispatch/call/publish decision."""

    __tablename__ = "kill_switches"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)  # engine | egress | publish | dispatch
    target: Mapped[str] = mapped_column(String(80), nullable=False)  # id or "*"
    scope_tenant_id: Mapped[str | None] = mapped_column(String(40), nullable=True)  # None = all tenants
    reason: Mapped[str] = mapped_column(String(200), nullable=False)
    engaged_by: Mapped[str] = mapped_column(String(80), nullable=False)
    engaged_at: Mapped[datetime] = _ts()
    released_by: Mapped[str | None] = mapped_column(String(80), nullable=True)
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    __table_args__ = (Index("ix_kill_switches_active", "kind", "target", "released_at"),)


class LifecycleState(Base):
    """FR-22.4 deletion-ledger watermark (system table, no tenant rows): how far the external ledger has
    been applied to this database. A restored backup starts behind and stays not-ready until it catches up."""

    __tablename__ = "lifecycle_state"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    applied_seq: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    chain_head: Mapped[str | None] = mapped_column(String(64))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ContractBallot(Base):
    """One immutable submission per person and original, separate from production review decisions."""

    __tablename__ = "contract_ballots"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), nullable=False)
    workspace_id: Mapped[str] = mapped_column(String(40), nullable=False)
    document_id: Mapped[str] = mapped_column(String(40), nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    revision_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    principal_id: Mapped[str] = mapped_column(String(40), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    answers: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    score: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = _ts()
    purged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "document_id", "revision"],
            ["revisions.tenant_id", "revisions.document_id", "revisions.revision"],
        ),
        UniqueConstraint("tenant_id", "document_id", "position"),
        UniqueConstraint("tenant_id", "document_id", "principal_id"),
        CheckConstraint("position BETWEEN 1 AND 3 AND revision = 1", name="contract_ballot_round"),
    )


SYSTEM_TABLES = {"egress_quota", "kill_switches", "lifecycle_state"}
TENANT_TABLES = [t.name for t in Base.metadata.sorted_tables if t.name not in SYSTEM_TABLES]
