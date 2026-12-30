"""Document lifecycle after deletion (FR-22.4): legal hold, physical purge, deletion ledger and restore.

Deletion is a tombstone first (``retention.delete_document``). After a grace period a purge removes the
stored bytes and scrubs every text-bearing derivative (revision IR, candidates, page labels, graph,
review values, receipt handles, filename) while keeping ids, hashes and counts for audit.

The deletion ledger is an append-only, hash-chained JSONL file kept outside the database (and outside
database backups). Each API deletion and purge appends before committing, then advances the
database watermark. A database restored from an older backup is therefore behind the ledger; readiness
stays false until ``apply_ledger`` has re-applied every newer entry, so purged documents never reappear.
Ledger entries carry ids, timestamps and counts only, never content or file names."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import func, select, text, update

from omniocr.domain.ids import TenantScope, new_id
from omniocr.identity.service import authorize
from omniocr.memory.service import invalidate_for_document
from omniocr.pipeline.queue import now
from omniocr.storage.artifacts import ArtifactStore
from omniocr.storage.db import Database, is_pg
from omniocr.storage.models import (
    Artifact,
    AuditEvent,
    CandidateRow,
    ContractBallot,
    Document,
    EvidenceReceiptRow,
    GraphRevisionRow,
    Job,
    LifecycleState,
    PageRow,
    ReviewDecisionRow,
    RevisionRow,
)

DEFAULT_GRACE = timedelta(days=7)
DEFAULT_BACKUP_RETENTION = timedelta(days=35)
STATE_ID = "deletions"
MAX_PURGE_BATCH = 500
GENESIS = "0" * 64


class LifecycleError(Exception):
    def __init__(self, code: str, detail: str = "", status: int = 409) -> None:
        super().__init__(f"{code}: {detail}")
        self.code, self.detail, self.status = code, detail, status


def ledger_path(var_dir: Path) -> Path:
    return Path(os.environ.get("OMNIOCR_DELETION_LEDGER") or var_dir / "ledger" / "deletions.jsonl")


def _hash(prev: str, body: dict[str, Any]) -> str:
    return hashlib.sha256(
        (prev + json.dumps(body, sort_keys=True, separators=(",", ":"))).encode()
    ).hexdigest()


class DeletionLedger:
    def __init__(self, path: Path) -> None:
        self.path = path

    def entries(self) -> list[dict[str, Any]]:
        try:
            data = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return []
        except (OSError, UnicodeError) as exc:
            raise LifecycleError("LEDGER_UNREADABLE", status=503) from exc
        if data and not data.endswith("\n"):
            raise LifecycleError("LEDGER_TAMPERED", "incomplete record", 500)
        out: list[dict[str, Any]] = []
        prev = GENESIS
        for i, line in enumerate(data.splitlines(), start=1):
            try:
                e = json.loads(line)
                if not isinstance(e, dict) or type(e.get("seq")) is not int:
                    raise ValueError
                body = {k: v for k, v in e.items() if k != "hash"}
                ok = e["seq"] == i and e["prev"] == prev and e["hash"] == _hash(prev, body)
            except (ValueError, KeyError, TypeError):
                ok = False
            if not ok:
                raise LifecycleError("LEDGER_TAMPERED", f"entry {i}", 500)
            required = {
                "purge": ("document_id", "backup_expires_at"),
                "tombstone": ("workspace_id", "tombstone_id"),
                "memory_delete": ("entry_key",),
            }
            kind = e.get("kind")
            if not isinstance(kind, str) or kind not in required:
                raise LifecycleError("LEDGER_UNSUPPORTED", f"entry {i}", 503)
            if not all(isinstance(e.get(k), str) and e[k] for k in ("tenant_id", "at", *required[kind])):
                raise LifecycleError("LEDGER_TAMPERED", f"entry {i}", 500)
            try:
                datetime.fromisoformat(e["at"])
            except ValueError as exc:
                raise LifecycleError("LEDGER_TAMPERED", f"entry {i}", 500) from exc
            out.append(e)
            prev = e["hash"]
        return out

    def append(self, body: dict[str, Any]) -> dict[str, Any]:
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            existing = self.entries()
            prev = existing[-1]["hash"] if existing else GENESIS
            entry = {**body, "seq": len(existing) + 1, "prev": prev}
            entry["hash"] = _hash(prev, entry)
            payload = (json.dumps(entry, sort_keys=True) + "\n").encode()
            if os.write(fd, payload) != len(payload):
                raise LifecycleError("LEDGER_WRITE_FAILED", status=503)
            os.fsync(fd)
            return entry
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)


@dataclass(frozen=True)
class PurgeResult:
    tenant_id: str
    document_id: str
    outcome: str  # purged / already_purged / held / missing
    counts: dict[str, int]
    blobs_removed: int


# ---------------------------------------------------------------- legal hold


def set_legal_hold(
    db: Database, scope: TenantScope, document_id: str, hold: bool, reason: str | None
) -> dict[str, Any]:
    authorize(scope, "documents:hold")
    if hold and not reason:
        raise LifecycleError("HOLD_REASON_REQUIRED", "a hold needs a reason", 422)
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
            raise LifecycleError("NOT_FOUND", "document", 404)
        if doc.purged_at is not None:
            raise LifecycleError("ALREADY_PURGED", "document", 409)
        doc.legal_hold, doc.hold_reason = hold, (reason if hold else None)
        s.add(
            AuditEvent(
                id=new_id("aud"),
                tenant_id=scope.tenant_id,
                actor=scope.principal_id,
                action="document.hold_set" if hold else "document.hold_released",
                target=doc.id,
            )
        )
        return {"document_id": doc.id, "legal_hold": doc.legal_hold, "deleted": doc.deleted_at is not None}


# ---------------------------------------------------------------- purge


def purge_document(db: Database, store: ArtifactStore, tenant_id: str, document_id: str) -> PurgeResult:
    """Idempotent. Re-tombstones a document a restored backup still shows as live; a hold always wins."""
    ts = now()
    keys: set[str] = set()
    counts: dict[str, int] = {}
    with db.maintenance_session(tenant_id) as s:
        doc = s.execute(
            select(Document)
            .where(Document.tenant_id == tenant_id, Document.id == document_id)
            .with_for_update()
        ).scalar_one_or_none()
        if doc is None:
            return PurgeResult(tenant_id, document_id, "missing", {}, 0)
        if doc.purged_at is not None:
            return PurgeResult(tenant_id, document_id, "already_purged", {}, 0)
        if doc.legal_hold:
            return PurgeResult(tenant_id, document_id, "held", {}, 0)
        job_ids = list(
            s.execute(select(Job.id).where(Job.tenant_id == tenant_id, Job.document_id == doc.id)).scalars()
        )
        if doc.deleted_at is None:
            doc.deleted_at = ts
            for j in s.execute(select(Job).where(Job.tenant_id == tenant_id, Job.id.in_(job_ids))).scalars():
                j.authorization_epoch = (j.authorization_epoch or 1) + 1
                if j.status in ("queued", "running"):
                    j.status, j.cancel_requested_at = "cancelled", ts
        arts = (
            s.execute(
                select(Artifact).where(
                    Artifact.tenant_id == tenant_id,
                    Artifact.purged_at.is_(None),
                    (Artifact.job_id.in_(job_ids)) | (Artifact.id == doc.source_artifact_id),
                )
            )
            .scalars()
            .all()
        )
        for a in arts:
            keys.add(a.storage_key)
            a.purged_at = ts
            a.tombstoned_at = a.tombstoned_at or ts
        counts["artifacts"] = len(arts)

        def scrub(model: Any, where: Any, values: dict[str, Any], name: str) -> None:
            res = s.execute(
                update(model).where(where, model.purged_at.is_(None)).values(purged_at=ts, **values)
            )
            counts[name] = int(res.rowcount or 0)  # type: ignore[attr-defined]

        def by_doc(m: Any) -> Any:
            return (m.tenant_id == tenant_id) & (m.document_id == doc.id)

        scrub(RevisionRow, by_doc(RevisionRow), {"ir": {"purged": True}}, "revisions")
        scrub(
            CandidateRow,
            (CandidateRow.tenant_id == tenant_id) & CandidateRow.job_id.in_(job_ids),
            {"data": {}},
            "candidates",
        )
        scrub(ContractBallot, by_doc(ContractBallot), {"answers": {}, "score": {}}, "contract_ballots")
        scrub(ReviewDecisionRow, by_doc(ReviewDecisionRow), {"value": None, "note": None}, "review_decisions")
        scrub(EvidenceReceiptRow, by_doc(EvidenceReceiptRow), {"handles": [], "coverage": {}}, "receipts")
        scrub(GraphRevisionRow, by_doc(GraphRevisionRow), {"graph": {}, "report": {}}, "graph_revisions")
        res = s.execute(
            update(PageRow)
            .where(PageRow.tenant_id == tenant_id, PageRow.job_id.in_(job_ids))
            .values(printed_label=None, render_meta=None)
        )
        counts["pages"] = int(res.rowcount or 0)  # type: ignore[attr-defined]
        counts["memory_entries"] = invalidate_for_document(s, tenant_id, doc.id, ts)
        doc.filename = ""
        doc.purged_at = ts
        still_used = set(
            s.execute(
                select(Artifact.storage_key).where(
                    Artifact.tenant_id == tenant_id,
                    Artifact.purged_at.is_(None),
                    Artifact.storage_key.in_(keys),
                )
            ).scalars()
        )
        s.add(
            AuditEvent(
                id=new_id("aud"),
                tenant_id=tenant_id,
                actor="system:lifecycle",
                action="document.purged",
                target=doc.id,
                data={"counts": counts},
            )
        )
    removed = 0
    root = store.root.resolve()
    for key in sorted(keys - still_used):
        path = (store.root / key).resolve()
        if root in path.parents and path.exists():
            path.unlink()
            removed += 1
    return PurgeResult(tenant_id, document_id, "purged", counts, removed)


def _state(s: Any) -> LifecycleState:
    row: LifecycleState | None = s.get(LifecycleState, STATE_ID)
    if row is None:
        row = LifecycleState(id=STATE_ID, applied_seq=0, chain_head=None)
        s.add(row)
    return row


def _advance(db: Database, entry: dict[str, Any]) -> None:
    with db.system_session() as s:
        st = _state(s)
        if entry["seq"] == st.applied_seq + 1:
            if entry["prev"] != (st.chain_head or GENESIS):
                raise LifecycleError("LEDGER_DIVERGED", status=503)
            st.applied_seq, st.chain_head, st.updated_at = entry["seq"], entry["hash"], now()


def advance(db: Database, entry: dict[str, Any]) -> None:
    """Record that ``entry`` has been applied (callers that append their own ledger entries)."""
    _advance(db, entry)


def _replay(db: Database, store: ArtifactStore, e: dict[str, Any]) -> str:
    if e.get("kind") == "memory_delete":
        from omniocr.memory.service import erase_entry

        with db.maintenance_session(e["tenant_id"]) as s:
            return (
                "memory_erased" if erase_entry(s, e["tenant_id"], e["entry_key"], now()) else "memory_absent"
            )
    if e.get("kind") == "tombstone":
        from omniocr.intake.retention import mark_deleted

        with db.maintenance_session(e["tenant_id"]) as s:
            doc = s.scalar(
                select(Document)
                .where(
                    Document.tenant_id == e["tenant_id"],
                    Document.id == e["tombstone_id"],
                    Document.workspace_id == e["workspace_id"],
                )
                .with_for_update()
            )
            if not doc:
                return "missing"
            if doc.legal_hold and doc.deleted_at is None:
                raise LifecycleError("RESTORE_HOLD_CONFLICT")
            deleted = mark_deleted(s, doc, datetime.fromisoformat(e["at"]), "system:lifecycle")
            return "already_deleted" if deleted.already_deleted else "tombstoned"
    if e.get("kind") != "purge":
        raise LifecycleError("LEDGER_UNSUPPORTED")
    result = purge_document(db, store, e["tenant_id"], e["document_id"])
    if result.outcome == "held":
        raise LifecycleError("RESTORE_HOLD_CONFLICT")
    return result.outcome


def _candidates(db: Database, cutoff: datetime, tenant_id: str | None) -> list[tuple[str, str]]:
    with db.system_session() as s:
        if is_pg(db.engine):
            rows = s.execute(
                text("SELECT tenant_id, document_id FROM omniocr_purge_candidates(:c)"), {"c": cutoff}
            )
            out = [(r[0], r[1]) for r in rows]
        else:
            q = select(Document.tenant_id, Document.id).where(
                Document.deleted_at.is_not(None),
                Document.deleted_at <= cutoff,
                Document.purged_at.is_(None),
                Document.legal_hold.is_(False),
            )
            out = [(r[0], r[1]) for r in s.execute(q.order_by(Document.deleted_at, Document.id))]
    return [c for c in out if tenant_id is None or c[0] == tenant_id][:MAX_PURGE_BATCH]


def purge_due(
    db: Database,
    store: ArtifactStore,
    ledger: DeletionLedger,
    *,
    grace: timedelta = DEFAULT_GRACE,
    backup_retention: timedelta = DEFAULT_BACKUP_RETENTION,
    tenant_id: str | None = None,
    at: datetime | None = None,
) -> list[PurgeResult]:
    status = ledger_status(db, ledger)
    if not status["ready"]:
        raise LifecycleError(status["reason"] or "LEDGER_BEHIND", "apply the deletion ledger first", 503)
    t = at or now()
    results = []
    for tid, did in _candidates(db, t - grace, tenant_id):
        entry = ledger.append(
            {
                "kind": "purge",
                "tenant_id": tid,
                "document_id": did,
                "at": t.isoformat(),
                "backup_expires_at": (t + backup_retention).isoformat(),
            }
        )
        res = purge_document(db, store, tid, did)
        _advance(db, entry)
        results.append(res)
    return results


def apply_ledger(db: Database, store: ArtifactStore, ledger: DeletionLedger) -> dict[str, Any]:
    """Replay ledger entries this database has not applied yet (after a restore). Idempotent."""
    entries = ledger.entries()
    with db.system_session() as s:
        st = _state(s)
        applied, head = st.applied_seq, st.chain_head
    if applied > len(entries):
        raise LifecycleError(
            "LEDGER_TRUNCATED", f"database applied {applied}, ledger has {len(entries)}", 500
        )
    if applied and entries[applied - 1]["hash"] != head:
        raise LifecycleError("LEDGER_DIVERGED", f"entry {applied}", 500)
    outcomes: dict[str, int] = {}
    for e in entries[applied:]:
        outcome = _replay(db, store, e)
        outcomes[outcome] = outcomes.get(outcome, 0) + 1
        _advance(db, e)
    return {"applied": len(entries) - applied, "ledger_seq": len(entries), "outcomes": outcomes}


def ledger_status(db: Database, ledger: DeletionLedger) -> dict[str, Any]:
    try:
        entries = ledger.entries()
    except LifecycleError as exc:
        return {"ready": False, "reason": exc.code, "ledger_seq": None, "applied_seq": None}
    return _ledger_progress(db, entries)


def _watermark(db: Database) -> tuple[int, str | None] | None:
    """Read the writer flag and deletion watermark in the same transaction, even on a fresh replica."""
    with db.system_session() as s:
        if is_pg(db.engine):
            readonly, applied, head = s.execute(
                text("""SELECT current_setting('transaction_read_only') = 'on' OR pg_is_in_recovery(),
                        state.applied_seq, state.chain_head FROM (SELECT 1) AS anchor
                        LEFT JOIN lifecycle_state AS state ON state.id = :key"""),
                {"key": STATE_ID},
            ).one()
            return None if readonly else (applied or 0, head)
        row = s.get(LifecycleState, STATE_ID)
        return (row.applied_seq, row.chain_head) if row else (0, None)


def _ledger_progress(db: Database, entries: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(entries)
    watermark = _watermark(db)
    if watermark is None:
        return {"ready": False, "reason": "DATABASE_READ_ONLY", "ledger_seq": n, "applied_seq": None}
    applied, head = watermark
    if 0 < applied <= n and entries[applied - 1]["hash"] != head:
        return {"ready": False, "reason": "LEDGER_DIVERGED", "ledger_seq": n, "applied_seq": applied}
    if applied < n:
        return {"ready": False, "reason": "RESTORE_LEDGER_PENDING", "ledger_seq": n, "applied_seq": applied}
    if applied > n:
        return {"ready": False, "reason": "LEDGER_TRUNCATED", "ledger_seq": n, "applied_seq": applied}
    return {"ready": True, "reason": None, "ledger_seq": n, "applied_seq": applied}


def deletion_report(
    db: Database,
    ledger: DeletionLedger,
    scope: TenantScope,
    document_id: str,
    grace: timedelta = DEFAULT_GRACE,
) -> dict[str, Any]:
    """Content-free state of one document's deletion, readable after the tombstone."""
    authorize(scope, "documents:delete")
    with db.tenant_session(scope) as s:
        doc = s.execute(
            select(Document).where(
                Document.tenant_id == scope.tenant_id,
                Document.workspace_id == scope.workspace_id,
                Document.id == document_id,
            )
        ).scalar_one_or_none()
        if doc is None:
            raise LifecycleError("NOT_FOUND", "document", 404)
        live_blobs = s.execute(
            select(func.count()).where(
                Artifact.tenant_id == scope.tenant_id,
                Artifact.purged_at.is_(None),
                Artifact.id == doc.source_artifact_id,
            )
        ).scalar_one()
        state = {
            "document_id": doc.id,
            "tombstoned_at": doc.deleted_at.isoformat() if doc.deleted_at else None,
            "purge_after": (doc.deleted_at + grace).isoformat() if doc.deleted_at else None,
            "purged_at": doc.purged_at.isoformat() if doc.purged_at else None,
            "legal_hold": doc.legal_hold,
            "source_bytes_present": bool(live_blobs),
        }
    entry = next(
        (
            e
            for e in reversed(ledger.entries())
            if e.get("kind") == "purge"
            and e["tenant_id"] == scope.tenant_id
            and e["document_id"] == document_id
        ),
        None,
    )
    return state | {
        "ledger_seq": entry["seq"] if entry else None,
        "backup_expires_at": entry["backup_expires_at"] if entry else None,
        "status": "purged"
        if doc.purged_at
        else "held"
        if doc.legal_hold
        else "tombstoned"
        if doc.deleted_at
        else "live",
    }


class RecoveryGate:
    """Share the verified ledger generation across API calls and background workers."""

    def __init__(self, db: Database, ledger: DeletionLedger) -> None:
        self.db, self.ledger = db, ledger
        # Only the file is cacheable. A live PostgreSQL pool can reconnect to an
        # older database without this process or the external ledger changing.
        self._verified: tuple[tuple[int, ...], int, str | None] | None = None

    def blocked(self) -> str | None:
        try:
            generation: tuple[int, ...]
            meta = self.ledger.path.stat()
            generation = (meta.st_dev, meta.st_ino, meta.st_size, meta.st_mtime_ns, meta.st_ctime_ns)
        except FileNotFoundError:
            generation = ()
        except OSError:
            return "LEDGER_UNREADABLE"
        cached = self._verified
        if cached and cached[0] == generation:
            if not is_pg(self.db.engine):
                return None
            watermark = _watermark(self.db)
            if watermark is None:
                return "DATABASE_READ_ONLY"
            if watermark == cached[1:]:
                return None
        self._verified = None
        try:
            entries = self.ledger.entries()
        except LifecycleError as exc:
            return exc.code
        status = _ledger_progress(self.db, entries)
        if not status["ready"]:
            return str(status["reason"])
        self._verified = (generation, len(entries), entries[-1]["hash"] if entries else None)
        return None
