"""Durable operator stop controls (FR-25.2).

Switches are rows in a system table, so every worker sees them on its next decision without a restart.
Kinds: ``engine`` (no new recognition calls), ``egress`` (no outbound send), ``publish`` (no revision
commit) and ``dispatch`` (no new work item claimed). ``target`` is an id or ``*``; ``tenant_id`` None
applies to every tenant. Releasing never deletes the row, so the history stays auditable."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

from sqlalchemy import or_, select

from omniocr.domain.ids import new_id
from omniocr.storage.db import Database
from omniocr.storage.models import KillSwitch

Kind = Literal["engine", "egress", "publish", "dispatch"]
KINDS: frozenset[str] = frozenset({"engine", "egress", "publish", "dispatch"})


class KillSwitches:
    def __init__(self, db: Database) -> None:
        self.db = db

    def engage(self, kind: Kind, target: str, reason: str, actor: str, tenant_id: str | None = None) -> str:
        if kind not in KINDS:
            raise ValueError(f"unknown kill switch kind {kind!r}")
        if not reason.strip():
            raise ValueError("a reason is required")
        sid = new_id("ks")
        with self.db.system_session() as s:
            s.add(
                KillSwitch(
                    id=sid,
                    kind=kind,
                    target=target,
                    scope_tenant_id=tenant_id,
                    reason=reason[:200],
                    engaged_by=actor[:80],
                )
            )
        return sid

    def release(self, switch_id: str, actor: str) -> bool:
        with self.db.system_session() as s:
            row = s.get(KillSwitch, switch_id)
            if row is None or row.released_at is not None:
                return False
            row.released_at, row.released_by = datetime.now(UTC), actor[:80]
            return True

    def engaged(self, kind: Kind, target: str, tenant_id: str | None = None) -> str | None:
        """Id of an active switch covering (kind, target, tenant), or None."""
        with self.db.system_session() as s:
            row = s.execute(
                select(KillSwitch.id)
                .where(
                    KillSwitch.kind == kind,
                    KillSwitch.released_at.is_(None),
                    KillSwitch.target.in_((target, "*")),
                    or_(KillSwitch.scope_tenant_id.is_(None), KillSwitch.scope_tenant_id == tenant_id),
                )
                .order_by(KillSwitch.engaged_at)
                .limit(1)
            ).scalar_one_or_none()
            return row

    def history(self) -> list[dict[str, object]]:
        with self.db.system_session() as s:
            return [
                {
                    "id": r.id,
                    "kind": r.kind,
                    "target": r.target,
                    "tenant_id": r.scope_tenant_id,
                    "reason": r.reason,
                    "engaged_by": r.engaged_by,
                    "released": r.released_at is not None,
                }
                for r in s.execute(select(KillSwitch).order_by(KillSwitch.engaged_at)).scalars()
            ]
