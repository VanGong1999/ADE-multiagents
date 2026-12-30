"""Curated workspace memory (FR-29.2-29.4).

An entry is a typed value - a field alias, a classification note or a workspace preference - never a field
value, OCR text, prompt, credential or instruction. Lifecycle: ``draft -> approved -> published ->
superseded``, plus ``revoked`` and a ``deleted`` tombstone. A proposal cannot approve itself: the approver
is a different principal holding ``memory:approve``. Publishing refuses a conflict (the same alias pointed
at another field, a different note or preference for the same key) unless the new entry explicitly
supersedes the old one; retrieval ranking never decides which of two contradicting entries is true.

Reads filter before they rank: tenant and workspace, entry kind, the job's admission time (an entry
published later does not exist for that job), then revocation, expiry, deletion and source availability -
which beat any pin. Ranking is exactness of applicability, trust tier, then id; the top ``k`` are used and
the rest are kept as pointers. Memory is a prior for label matching only: a value still has to be grounded
in the current document."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from omniocr.agent_runtime.skills import UNSAFE_TEXT
from omniocr.domain.ids import TenantScope, new_id
from omniocr.identity.service import authorize
from omniocr.pipeline.queue import now
from omniocr.storage.db import Database
from omniocr.storage.models import (
    AuditEvent,
    ContextManifestRow,
    Document,
    Job,
    MemoryEntryRow,
    MemorySource,
    Principal,
    ReviewItem,
)

Kind = Literal["field_alias", "classification_note", "workspace_preference"]
KINDS: tuple[str, ...] = ("field_alias", "classification_note", "workspace_preference")
FORBIDDEN_KINDS = frozenset({"field_value", "ocr_text", "prompt", "credential", "instruction", "raw_image"})
APPLICABILITY_KEYS = ("schema", "document_type", "language", "provider", "defect")
PREFERENCES: dict[str, frozenset[str]] = {
    "review_queue_order": frozenset({"oldest_first", "critical_first"}),
    "evidence_overlay": frozenset({"boxes", "none"}),
    "default_locale": frozenset({"zh-CN", "en"}),
}
TRUST_RANK = {"curated": 0, "proposed": 1}
DEFAULT_TOP_K = 5
MAX_TOP_K = 20
MAX_SCAN = 500
FIELD_PATH = re.compile(r"^[a-z][a-z0-9_]{0,63}(\[\]\.[a-z][a-z0-9_]{0,63}){0,2}$")
CODE = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")
SECRETS = re.compile(r"\bok\.[a-z0-9_]+\.|\bsk-[A-Za-z0-9]{8,}|-----BEGIN|\bBearer\s", re.IGNORECASE)
DIGITS = re.compile(r"\d")


class MemoryStoreError(Exception):
    def __init__(self, code: str, detail: str = "", status: int = 409, extra: dict[str, Any] | None = None):
        super().__init__(code)
        self.code, self.detail, self.status, self.extra = code, detail, status, extra or {}


class AliasValue(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    field: str = Field(pattern=FIELD_PATH.pattern)
    alias: str = Field(min_length=1, max_length=32)


class NoteValue(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    label: str = Field(pattern=CODE.pattern)
    note: str = Field(min_length=1, max_length=200)


class PreferenceValue(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    key: str
    value: str


VALUE_MODELS: dict[str, type[BaseModel]] = {
    "field_alias": AliasValue,
    "classification_note": NoteValue,
    "workspace_preference": PreferenceValue,
}


def _digest(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def aware(dt: datetime | None) -> datetime | None:
    if dt is None or dt.tzinfo is not None:
        return dt
    return dt.replace(tzinfo=now().tzinfo)


def screen_text(text: str, what: str) -> None:
    hit = UNSAFE_TEXT.search(text) or SECRETS.search(text)
    if hit:
        raise MemoryStoreError("MEMORY_CONTENT_REFUSED", f"{what}: {hit.group(0)[:24]}", 422)


def validate_value(kind: str, raw: Any) -> dict[str, Any]:
    if kind in FORBIDDEN_KINDS:
        raise MemoryStoreError("MEMORY_KIND_FORBIDDEN", f"{kind} is never stored as long-term memory", 422)
    model = VALUE_MODELS.get(kind)
    if model is None:
        raise MemoryStoreError("MEMORY_KIND_UNKNOWN", kind, 422)
    try:
        v = model.model_validate(raw)
    except ValidationError as exc:
        raise MemoryStoreError("MEMORY_VALUE_INVALID", exc.errors()[0]["msg"][:200], 422) from exc
    if isinstance(v, AliasValue):
        screen_text(v.alias, "alias")
        if len(DIGITS.findall(v.alias)) >= 3:
            raise MemoryStoreError("ALIAS_LOOKS_LIKE_VALUE", "an alias is a label, not a value", 422)
    elif isinstance(v, NoteValue):
        screen_text(v.note, "note")
    elif isinstance(v, PreferenceValue) and v.value not in PREFERENCES.get(v.key, frozenset()):
        raise MemoryStoreError("PREFERENCE_UNKNOWN", f"{v.key}={v.value}", 422)
    return v.model_dump()


def validate_applicability(kind: str, raw: Any) -> dict[str, str]:
    if not isinstance(raw, dict) or not set(raw) <= set(APPLICABILITY_KEYS):
        raise MemoryStoreError(
            "APPLICABILITY_INVALID", f"keys must be within {list(APPLICABILITY_KEYS)}", 422
        )
    out: dict[str, str] = {}
    for k, v in raw.items():
        if not isinstance(v, str) or not 1 <= len(v) <= 64:
            raise MemoryStoreError("APPLICABILITY_INVALID", k, 422)
        screen_text(v, k)
        out[k] = v
    if kind == "field_alias" and "schema" not in out:
        raise MemoryStoreError("APPLICABILITY_INVALID", "a field alias applies to one schema", 422)
    return out


def conflict_key(kind: str, applicability: dict[str, Any], value: dict[str, Any]) -> str:
    """Entries that share this key must agree; ``value`` is excluded except for its subject."""
    subject = {"field_alias": "alias", "classification_note": "label", "workspace_preference": "key"}[kind]
    return _digest([kind, applicability, value.get(subject)])


def entry_json(row: MemoryEntryRow, now_: datetime | None = None) -> dict[str, Any]:
    t = now_ or now()
    exp = aware(row.expires_at)
    return {
        "id": row.id,
        "entry_key": row.entry_key,
        "revision": row.revision,
        "kind": row.kind,
        "status": row.status,
        "origin": row.origin,
        "trust_tier": row.trust_tier,
        "applicability": row.applicability,
        "value": row.value if row.deleted_at is None else None,
        "content_digest": row.content_digest,
        "source_refs": row.source_refs,
        "created_by": row.created_by,
        "reviewed_by": row.reviewed_by,
        "conflict_with": row.conflict_with,
        "supersedes": row.supersedes,
        "expires_at": exp.isoformat() if exp else None,
        "expired": bool(exp and exp <= t),
        "published_at": row.published_at.isoformat() if row.published_at else None,
        "revoked_at": row.revoked_at.isoformat() if row.revoked_at else None,
        "revoke_reason": row.revoke_reason,
        "deleted": row.deleted_at is not None,
    }


@dataclass
class Recall:
    """What a reader may use, what was excluded and why, and what was cut by ``k``."""

    entries: list[MemoryEntryRow] = field(default_factory=list)
    excluded: list[tuple[str, str]] = field(default_factory=list)
    elided: list[str] = field(default_factory=list)

    @property
    def fallback(self) -> str | None:
        return None if self.entries else "NO_APPLICABLE_MEMORY"

    def to_json(self) -> dict[str, Any]:
        return {
            "entries": [
                {"id": e.id, "revision": e.revision, "kind": e.kind, "digest": e.content_digest}
                for e in self.entries
            ],
            "excluded": [{"id": i, "reason": r} for i, r in self.excluded],
            "elided": self.elided,
            "fallback": self.fallback,
        }


def recall(
    s: Session,
    tenant_id: str,
    workspace_id: str,
    kinds: tuple[str, ...],
    facts: dict[str, str],
    *,
    as_of: datetime,
    k: int = DEFAULT_TOP_K,
) -> Recall:
    """Server-side read path; callers have already authorized the principal or the job."""
    t, as_of_ = now(), aware(as_of)
    assert as_of_ is not None
    rows = (
        s.execute(
            select(MemoryEntryRow)
            .where(
                MemoryEntryRow.tenant_id == tenant_id,
                MemoryEntryRow.workspace_id == workspace_id,
                MemoryEntryRow.kind.in_(kinds),
                MemoryEntryRow.published_at.is_not(None),
            )
            .order_by(MemoryEntryRow.id)
            .limit(MAX_SCAN)
        )
        .scalars()
        .all()
    )
    out = Recall()
    live: list[tuple[int, int, str, MemoryEntryRow]] = []
    doc_ids = {d for r in rows for d in _source_docs(r)}
    live_docs = (
        set(
            s.execute(
                select(Document.id).where(
                    Document.tenant_id == tenant_id,
                    Document.id.in_(doc_ids),
                    Document.deleted_at.is_(None),
                )
            ).scalars()
        )
        if doc_ids
        else set()
    )
    for r in rows:
        published = aware(r.published_at)
        superseded = aware(r.superseded_at)
        if published is None or published > as_of_ or (superseded is not None and superseded <= as_of_):
            continue  # not part of this reader's snapshot
        if any(fk not in facts or facts[fk] != fv for fk, fv in r.applicability.items()):
            continue
        reason = None
        if r.deleted_at is not None:
            reason = "DELETED"
        elif r.revoked_at is not None:
            reason = f"REVOKED:{r.revoke_reason or 'MANUAL'}"
        elif (exp := aware(r.expires_at)) is not None and exp <= t:
            reason = "EXPIRED"
        elif any(d not in live_docs for d in _source_docs(r)):
            reason = "SOURCE_DELETED"
        if reason:
            out.excluded.append((r.id, reason))
            continue
        live.append((-len(r.applicability), TRUST_RANK.get(r.trust_tier, 9), r.id, r))
    live.sort(key=lambda x: x[:3])
    k = max(1, min(k, MAX_TOP_K))
    out.entries = [x[3] for x in live[:k]]
    out.elided = [x[2] for x in live[k:]]
    return out


def _source_docs(r: MemoryEntryRow) -> list[str]:
    return [str(x["id"]) for x in r.source_refs or [] if isinstance(x, dict) and x.get("kind") == "document"]


def invalidate_for_document(s: Session, tenant_id: str, document_id: str, at: datetime) -> int:
    """Revoke every entry learned from a deleted document (FR-29.4). Idempotent."""
    ids = list(
        s.execute(
            select(MemorySource.entry_id).where(
                MemorySource.tenant_id == tenant_id, MemorySource.document_id == document_id
            )
        ).scalars()
    )
    if not ids:
        return 0
    res = s.execute(
        update(MemoryEntryRow)
        .where(
            MemoryEntryRow.tenant_id == tenant_id,
            MemoryEntryRow.id.in_(ids),
            MemoryEntryRow.revoked_at.is_(None),
        )
        .values(revoked_at=at, revoke_reason="SOURCE_DELETED")
    )
    return int(res.rowcount or 0)  # type: ignore[attr-defined]


def erase_entry(s: Session, tenant_id: str, entry_key: str, at: datetime) -> int:
    """Tombstone every revision of a logical entry: value and applicability are scrubbed, ids kept."""
    res = s.execute(
        update(MemoryEntryRow)
        .where(
            MemoryEntryRow.tenant_id == tenant_id,
            MemoryEntryRow.entry_key == entry_key,
            MemoryEntryRow.deleted_at.is_(None),
        )
        .values(deleted_at=at, status="deleted", value={}, applicability={}, source_fingerprints=[])
    )
    return int(res.rowcount or 0)  # type: ignore[attr-defined]


class MemoryService:
    def __init__(self, db: Database, var_dir: Path) -> None:
        self.db = db
        self.var_dir = var_dir

    # ------------------------------------------------------------------ helpers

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

    def _row(self, s: Session, scope: TenantScope, entry_id: str, lock: bool = False) -> MemoryEntryRow:
        q = select(MemoryEntryRow).where(
            MemoryEntryRow.tenant_id == scope.tenant_id,
            MemoryEntryRow.workspace_id == scope.workspace_id,
            MemoryEntryRow.id == entry_id,
        )
        row = s.execute(q.with_for_update() if lock else q).scalar_one_or_none()
        if row is None:
            raise MemoryStoreError("NOT_FOUND", entry_id, 404)
        return row

    def _sources(self, s: Session, scope: TenantScope, refs: Any) -> tuple[list[dict[str, str]], list[str]]:
        if not isinstance(refs, list) or not 1 <= len(refs) <= 10:
            raise MemoryStoreError("SOURCE_REQUIRED", "1-10 source refs (document, review_item or job)", 422)
        out, fps = [], []
        for ref in refs:
            extra: dict[str, str] | None = None
            kind, rid = (ref or {}).get("kind"), (ref or {}).get("id")
            if not isinstance(rid, str) or len(rid) > 40:
                raise MemoryStoreError("SOURCE_INVALID", str(ref)[:60], 422)
            if kind == "document":
                d = s.execute(
                    select(Document).where(
                        Document.tenant_id == scope.tenant_id,
                        Document.workspace_id == scope.workspace_id,
                        Document.id == rid,
                        Document.deleted_at.is_(None),
                    )
                ).scalar_one_or_none()
                fp = d.sha256 if d else None
            elif kind == "review_item":
                ri = s.execute(
                    select(ReviewItem).where(
                        ReviewItem.tenant_id == scope.tenant_id,
                        ReviewItem.workspace_id == scope.workspace_id,
                        ReviewItem.id == rid,
                    )
                ).scalar_one_or_none()
                fp = f"{ri.id}:v{ri.version}" if ri else None
            elif kind == "job":
                j = s.execute(
                    select(Job).where(
                        Job.tenant_id == scope.tenant_id,
                        Job.workspace_id == scope.workspace_id,
                        Job.id == rid,
                    )
                ).scalar_one_or_none()
                fp = f"{j.id}:{j.document_id}" if j else None
                extra = {"kind": "document", "id": j.document_id} if j else None
            else:
                raise MemoryStoreError("SOURCE_INVALID", f"kind {kind!r}", 422)
            if fp is None:
                raise MemoryStoreError("SOURCE_NOT_FOUND", f"{kind}:{rid}", 422)
            out.append({"kind": kind, "id": rid})
            fps.append(_digest([kind, rid, fp]))
            if extra:
                out.append(extra)
        dedup = {(r["kind"], r["id"]): r for r in out}
        return list(dedup.values()), fps

    # ------------------------------------------------------------------ write path

    def propose(
        self,
        scope: TenantScope,
        kind: str,
        value: Any,
        applicability: Any,
        source_refs: Any,
        *,
        expires_in_days: int | None = None,
        revises: str | None = None,
    ) -> dict[str, Any]:
        authorize(scope, "memory:propose")
        val = validate_value(kind, value)
        app = validate_applicability(kind, applicability or {})
        if expires_in_days is not None and not 1 <= expires_in_days <= 3650:
            raise MemoryStoreError("EXPIRY_INVALID", "1-3650 days", 422)
        digest = _digest([kind, app, val])
        with self.db.tenant_session(scope) as s:
            refs, fps = self._sources(s, scope, source_refs)
            same = s.execute(
                select(MemoryEntryRow).where(
                    MemoryEntryRow.tenant_id == scope.tenant_id,
                    MemoryEntryRow.workspace_id == scope.workspace_id,
                    MemoryEntryRow.content_digest == digest,
                    MemoryEntryRow.status.in_(("draft", "approved", "published")),
                    MemoryEntryRow.revoked_at.is_(None),
                )
            ).scalar_one_or_none()
            if same is not None:
                return entry_json(same) | {"deduplicated": True}
            key, rev, supersedes = new_id("mem"), 1, None
            if revises:
                old = self._row(s, scope, revises)
                if old.kind != kind or old.deleted_at is not None:
                    raise MemoryStoreError("REVISION_INVALID", "revise an entry of the same kind", 422)
                latest = s.execute(
                    select(MemoryEntryRow.revision)
                    .where(
                        MemoryEntryRow.tenant_id == scope.tenant_id, MemoryEntryRow.entry_key == old.entry_key
                    )
                    .order_by(MemoryEntryRow.revision.desc())
                    .limit(1)
                ).scalar_one()
                key, rev, supersedes = old.entry_key, latest + 1, old.id
            pr = s.get(Principal, scope.principal_id)
            origin = "human" if pr is None or pr.kind == "user" else "system"
            row = MemoryEntryRow(
                id=new_id("mre"),
                tenant_id=scope.tenant_id,
                workspace_id=scope.workspace_id,
                entry_key=key,
                revision=rev,
                kind=kind,
                status="draft",
                origin=origin,
                trust_tier="proposed",
                applicability=app,
                value=val,
                content_digest=digest,
                source_refs=refs,
                source_fingerprints=fps,
                created_by=scope.principal_id,
                supersedes=supersedes,
                expires_at=now() + timedelta(days=expires_in_days) if expires_in_days else None,
            )
            s.add(row)
            for r in refs:
                if r["kind"] == "document":
                    s.add(
                        MemorySource(
                            id=new_id("mrs"), tenant_id=scope.tenant_id, entry_id=row.id, document_id=r["id"]
                        )
                    )
            self._audit(s, scope, "memory.proposed", row.id, {"kind": kind, "revision": rev})
            s.flush()
            return entry_json(row)

    def approve(self, scope: TenantScope, entry_id: str) -> dict[str, Any]:
        authorize(scope, "memory:approve")
        with self.db.tenant_session(scope) as s:
            row = self._row(s, scope, entry_id, lock=True)
            if row.status != "draft":
                raise MemoryStoreError("INVALID_TRANSITION", f"{row.status} -> approved")
            if row.created_by == scope.principal_id:
                raise MemoryStoreError("SELF_APPROVAL", "the author cannot approve their own entry", 403)
            row.status, row.reviewed_by, row.trust_tier = "approved", scope.principal_id, "curated"
            self._audit(s, scope, "memory.approved", row.id, {})
            return entry_json(row)

    def publish(self, scope: TenantScope, entry_id: str, supersedes: str | None = None) -> dict[str, Any]:
        """Make an approved entry readable. A conflicting published entry blocks this unless it is named in
        ``supersedes`` (or is the previous revision of the same entry)."""
        authorize(scope, "memory:approve")
        with self.db.tenant_session(scope) as s:
            row = self._row(s, scope, entry_id, lock=True)
            if row.status != "approved" or row.revoked_at is not None:
                raise MemoryStoreError("INVALID_TRANSITION", f"{row.status} -> published")
            key = conflict_key(row.kind, row.applicability, row.value)
            replaced = {x for x in (row.supersedes, supersedes) if x}
            current = (
                s.execute(
                    select(MemoryEntryRow).where(
                        MemoryEntryRow.tenant_id == scope.tenant_id,
                        MemoryEntryRow.workspace_id == scope.workspace_id,
                        MemoryEntryRow.kind == row.kind,
                        MemoryEntryRow.status == "published",
                        MemoryEntryRow.revoked_at.is_(None),
                    )
                )
                .scalars()
                .all()
            )
            clashes = [
                c
                for c in current
                if c.id != row.id
                and c.id not in replaced
                and conflict_key(c.kind, c.applicability, c.value) == key
                and c.content_digest != row.content_digest
            ]
            if clashes:
                row.conflict_with = clashes[0].id
                self._audit(s, scope, "memory.conflict", row.id, {"with": clashes[0].id})
                s.commit()
                raise MemoryStoreError(
                    "MEMORY_CONFLICT",
                    "an entry with the same subject says something else; supersede it explicitly",
                    409,
                    {"conflict_with": clashes[0].id},
                )
            ts = now()
            for c in current:
                if c.id in replaced:
                    c.status, c.superseded_at = "superseded", ts
            row.status, row.published_at, row.conflict_with = "published", ts, None
            self._audit(s, scope, "memory.published", row.id, {"supersedes": sorted(replaced)})
            return entry_json(row)

    def revoke(self, scope: TenantScope, entry_id: str, reason: str) -> dict[str, Any]:
        """Emergency stop: the next read, tool use and publication ignore the entry, pinned or not."""
        authorize(scope, "memory:approve")
        if not CODE.match(reason):
            raise MemoryStoreError("REASON_INVALID", "an UPPER_SNAKE reason code", 422)
        with self.db.tenant_session(scope) as s:
            row = self._row(s, scope, entry_id, lock=True)
            if row.revoked_at is None:
                row.revoked_at, row.revoke_reason, row.status = now(), reason, "revoked"
                self._audit(s, scope, "memory.revoked", row.id, {"reason": reason})
            return entry_json(row)

    def delete(self, scope: TenantScope, entry_id: str) -> dict[str, Any]:
        """Tombstone all revisions; the deletion is recorded in the external ledger first, so a restored
        backup re-applies it before serving reads."""
        from omniocr.intake.lifecycle import (
            DeletionLedger,
            LifecycleError,
            advance,
            ledger_path,
            ledger_status,
        )

        authorize(scope, "memory:approve")
        with self.db.tenant_session(scope) as s:
            row = self._row(s, scope, entry_id)
            key = row.entry_key
        ledger = DeletionLedger(ledger_path(self.var_dir))
        status = ledger_status(self.db, ledger)
        if not status["ready"]:
            raise LifecycleError(status["reason"] or "LEDGER_BEHIND", "apply the deletion ledger first", 503)
        entry = ledger.append(
            {"kind": "memory_delete", "tenant_id": scope.tenant_id, "entry_key": key, "at": now().isoformat()}
        )
        with self.db.tenant_session(scope) as s:
            n = erase_entry(s, scope.tenant_id, key, now())
            self._audit(s, scope, "memory.deleted", key, {"revisions": n})
        advance(self.db, entry)
        return {"entry_key": key, "revisions_erased": n, "ledger_seq": entry["seq"]}

    # ------------------------------------------------------------------ read path

    def list(self, scope: TenantScope, status: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        authorize(scope, "memory:read")
        with self.db.tenant_session(scope) as s:
            q = select(MemoryEntryRow).where(
                MemoryEntryRow.tenant_id == scope.tenant_id,
                MemoryEntryRow.workspace_id == scope.workspace_id,
            )
            if status:
                q = q.where(MemoryEntryRow.status == status)
            rows = s.execute(q.order_by(MemoryEntryRow.id.desc()).limit(min(limit, 500))).scalars().all()
            t = now()
            return [entry_json(r, t) for r in rows]

    def search(
        self,
        scope: TenantScope,
        facts: dict[str, str],
        kinds: tuple[str, ...] = KINDS,
        k: int = DEFAULT_TOP_K,
    ) -> dict[str, Any]:
        authorize(scope, "memory:read")
        with self.db.tenant_session(scope) as s:
            r = recall(s, scope.tenant_id, scope.workspace_id, kinds, facts, as_of=now(), k=k)
            return r.to_json() | {"items": [entry_json(e) for e in r.entries]}

    def dependents(self, scope: TenantScope, entry_id: str, limit: int = 200) -> dict[str, Any]:
        """Jobs whose recorded context used this entry (FR-29.4 impact list)."""
        authorize(scope, "memory:read")
        with self.db.tenant_session(scope) as s:
            row = self._row(s, scope, entry_id)
            job_ids = select(Job.id).where(
                Job.tenant_id == scope.tenant_id, Job.workspace_id == scope.workspace_id
            )
            manifests = s.execute(
                select(ContextManifestRow.job_id, ContextManifestRow.manifest)
                .where(
                    ContextManifestRow.tenant_id == scope.tenant_id, ContextManifestRow.job_id.in_(job_ids)
                )
                .order_by(ContextManifestRow.created_at.desc())
                .limit(MAX_SCAN * 4)
            ).all()
            jobs = sorted({j for j, m in manifests if row.id in (m or {}).get("memory_entry_ids", [])})
            return {"entry_id": row.id, "jobs": jobs[:limit], "truncated": len(jobs) > limit}
