"""Document deletion (FR-35.2, tombstone-before-read).

Deletion is a tombstone written in one transaction: the document, every artifact produced for its jobs
(source, renders, raw responses, IR, exports) and the jobs' authorization epoch. From that commit on,
every read path returns 404, in-flight workers are fenced (epoch mismatch / cancellation), and an
idempotent resubmit with the old key is refused. Physical purge of blobs is a separate, later step.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from omniocr.domain.ids import TenantScope, new_id
from omniocr.identity.service import authorize
from omniocr.memory.service import invalidate_for_document
from omniocr.pipeline.queue import cancel_loaded_job, now
from omniocr.storage.db import Database
from omniocr.storage.models import Artifact, AuditEvent, Document, Job

if TYPE_CHECKING:
    from omniocr.intake.lifecycle import DeletionLedger


@dataclass(frozen=True)
class Tombstone:
    document_id: str
    artifacts: int
    jobs: int
    already_deleted: bool


def delete_document(
    db: Database, scope: TenantScope, document_id: str, *, ledger: DeletionLedger | None = None
) -> Tombstone:
    authorize(scope, "documents:delete")
    with db.tenant_session(scope) as s:
        doc = s.execute(
            select(Document)
            .where(
                Document.tenant_id == scope.tenant_id,
                Document.workspace_id == scope.workspace_id,
                Document.id == document_id,
            )
            .with_for_update()
        ).scalar_one_or_none()
        if doc is None:
            raise LookupError(document_id)
        if doc.deleted_at is not None:
            return Tombstone(document_id, 0, 0, True)
        if doc.legal_hold:
            raise PermissionError("LEGAL_HOLD")
        ts = now()
        entry = None
        if ledger is not None:
            # A rollback during the grace period must not make this document live.
            entry = ledger.append(
                {
                    "kind": "tombstone",
                    "tenant_id": scope.tenant_id,
                    "workspace_id": scope.workspace_id,
                    "tombstone_id": doc.id,
                    "at": ts.isoformat(),
                }
            )
        tombstone = mark_deleted(s, doc, ts, scope.principal_id)
    if entry:
        from omniocr.intake.lifecycle import advance

        advance(db, entry)
    return tombstone


def mark_deleted(s: Session, doc: Document, ts: datetime, actor: str) -> Tombstone:
    """Tombstone a row locked by an authorized delete or lifecycle replay."""
    if doc.deleted_at is not None:
        return Tombstone(doc.id, 0, 0, True)
    if doc.legal_hold:
        raise PermissionError("LEGAL_HOLD")
    doc.deleted_at = ts
    invalidate_for_document(s, doc.tenant_id, doc.id, ts)
    jobs = (
        s.execute(
            select(Job).where(Job.tenant_id == doc.tenant_id, Job.document_id == doc.id).with_for_update()
        )
        .scalars()
        .all()
    )
    job_ids = [j.id for j in jobs]
    for j in jobs:
        j.authorization_epoch = (j.authorization_epoch or 1) + 1
        cancel_loaded_job(s, j)
    res = s.execute(
        update(Artifact)
        .where(
            Artifact.tenant_id == doc.tenant_id,
            Artifact.tombstoned_at.is_(None),
            (Artifact.job_id.in_(job_ids)) | (Artifact.id == doc.source_artifact_id),
        )
        .values(tombstoned_at=ts)
    )
    s.add(
        AuditEvent(
            id=new_id("aud"),
            tenant_id=doc.tenant_id,
            actor=actor,
            action="document.tombstoned",
            target=doc.id,
        )
    )
    count = int(res.rowcount or 0)  # type: ignore[attr-defined]
    return Tombstone(doc.id, count, len(job_ids), False)


def document_live(s: Session, tenant_id: str, document_id: str) -> bool:
    deleted = s.execute(
        select(Document.deleted_at).where(Document.tenant_id == tenant_id, Document.id == document_id)
    ).one_or_none()
    return deleted is not None and deleted[0] is None
