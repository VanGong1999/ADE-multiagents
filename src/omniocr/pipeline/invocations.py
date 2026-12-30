"""Invocation ledger (FR-28.3, FR-38.2, FR-38.4).

A logical effect has a ``work_key`` (tenant, workspace, job, node semantics, target, fixed input digest)
that spans retries; each attempt gets its own ledger row. The intent is committed before the effect.

* a succeeded row with the same request fingerprint is reused by later attempts (finished work is not
  redone after a crash);
* a remote request whose delivery is uncertain after a recorded send is ``unknown_delivery``.
  It stays charged and is never resent automatically.
* a local effect left unfinished by a crash is ``abandoned`` and may run again (nothing left the host).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, with_expression

from omniocr.agent_runtime.broker import Broker, ToolDenied
from omniocr.domain.ids import TenantScope, new_id
from omniocr.domain.states import NodeStatus
from omniocr.pipeline.queue import LateResult, Lease, now
from omniocr.storage.db import Database
from omniocr.storage.models import Invocation, Job, WorkItem

Delivery = Literal["local", "remote", "cache"]
STATES = frozenset(
    {"intent", "sent", "succeeded", "failed", "unknown_delivery", "abandoned", "reused", "blocked"}
)
OUTCOME_CLASSES = frozenset(
    {
        "denied",
        "budget_exhausted",
        "invalid_input",
        "schema_drift",
        "expired",
        "timeout",
        "cancelled",
        "unavailable",
        "unknown_delivery",
    }
)
OPEN = ("intent", "sent")


def _h(body: Any) -> str:
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()


def work_key(scope: TenantScope, job_id: str, node_id: str, target: str, input_digest: str) -> str:
    return _h(["wk1", scope.tenant_id, scope.workspace_id, job_id, node_id, target, input_digest])


def request_fingerprint(tool: str, provider: str, version: str | None, params: dict[str, Any]) -> str:
    return _h(["rf1", tool, provider, version, params])


@dataclass(frozen=True)
class Begin:
    invocation_id: str
    reuse_artifact_id: str | None = None
    reused_from: str | None = None
    blocked: str | None = None


def _active(s: Session, lease: Lease) -> bool:
    """Serialize call transitions with cancellation and watchdog fencing on the work item."""
    record = s.execute(
        select(WorkItem, Job.status, Job.cancel_requested_at, Job.deadline_at)
        .join(Job, Job.id == WorkItem.job_id)
        .where(
            WorkItem.id == lease.item_id,
            WorkItem.job_id == lease.job_id,
            WorkItem.tenant_id == lease.scope.tenant_id,
            WorkItem.node_id == lease.node_id,
            WorkItem.stage == lease.stage,
            WorkItem.attempt == lease.attempt,
            Job.tenant_id == lease.scope.tenant_id,
            Job.workspace_id == lease.scope.workspace_id,
        )
        .with_for_update(of=WorkItem)
    ).one_or_none()
    if record is None:
        raise LateResult(lease.item_id)
    item, status, cancelled, deadline = record
    ts = now()
    if deadline is not None and deadline.tzinfo is None:
        deadline = deadline.replace(tzinfo=UTC)
    end = item.lease_expires_at
    if end is not None and end.tzinfo is None:
        end = end.replace(tzinfo=UTC)
    return (
        status == "running"
        and cancelled is None
        and (deadline is None or deadline > ts)
        and item.status == NodeStatus.RUNNING.value
        and item.lease_epoch == lease.epoch
        and end is not None
        and end > ts
    )


def _blocked_code(row: Invocation) -> str:
    return "RETRY_RECEIPT_UNAVAILABLE" if row.reason == "RETRY_RECEIPT_UNAVAILABLE" else "UNKNOWN_DELIVERY"


def _duplicate(row: Invocation, fp: str, tool: str, provider: str) -> Begin:
    if (row.request_fp, row.tool, row.provider) != (fp, tool, provider):
        return Begin(row.id, blocked="INVOCATION_MISMATCH")
    if row.state in ("succeeded", "reused") and row.result_artifact_id:
        source = (row.reason or "").removeprefix("reused:") if row.state == "reused" else row.id
        return Begin(row.id, row.result_artifact_id, source)
    if row.state in ("unknown_delivery", "blocked"):
        return Begin(row.id, blocked=_blocked_code(row))
    return Begin(row.id, blocked="INVOCATION_IN_PROGRESS" if row.state in OPEN else "INVOCATION_CLOSED")


class InvocationLedger:
    def __init__(self, db: Database) -> None:
        self.db = db

    def begin(
        self,
        lease: Lease,
        *,
        key: str,
        request_fp: str,
        tool: str,
        provider: str,
        delivery: Delivery,
        receipt_only: bool = False,
    ) -> Begin:
        for _ in range(2):
            try:
                return self._begin_once(lease, key, request_fp, tool, provider, delivery, receipt_only)
            except IntegrityError:  # a concurrent duplicate of this attempt won the insert; read it back
                continue
        return self._begin_once(lease, key, request_fp, tool, provider, delivery, receipt_only)

    def _begin_once(
        self,
        lease: Lease,
        key: str,
        request_fp: str,
        tool: str,
        provider: str,
        delivery: Delivery,
        receipt_only: bool,
    ) -> Begin:
        with self.db.tenant_session(lease.scope) as s:
            active = _active(s, lease)
            prior = (
                s.execute(
                    select(Invocation)
                    .where(Invocation.job_id == lease.job_id, Invocation.work_key == key)
                    .order_by(Invocation.attempt, Invocation.created_at)
                )
                .scalars()
                .all()
            )
            mine = next((p for p in prior if p.attempt == lease.attempt), None)
            if mine is not None:
                if not active or mine.work_item_id != lease.item_id:
                    raise LateResult(lease.item_id)
                return _duplicate(mine, request_fp, tool, provider)
            if active:
                for previous in prior:
                    if previous.state in OPEN:
                        previous.state = "unknown_delivery" if previous.delivery == "remote" else "abandoned"
                        previous.reason = "ATTEMPT_INTERRUPTED"
                        previous.updated_at = now()
            row = Invocation(
                id=new_id("inv"),
                tenant_id=lease.scope.tenant_id,
                job_id=lease.job_id,
                work_item_id=lease.item_id,
                node_id=lease.node_id,
                attempt=lease.attempt,
                work_key=key,
                request_fp=request_fp,
                tool=tool,
                provider=provider,
                delivery=delivery,
                state="intent",
                materialized=[],
            )
            uncertain = [p for p in prior if p.state == "unknown_delivery"]
            done = [
                p
                for p in prior
                if p.state == "succeeded"
                and p.request_fp == request_fp
                and p.tool == tool
                and p.provider == provider
                and p.node_id == lease.node_id
            ]
            if not active:
                row.state, row.reason = "failed", "CANCELLED_BEFORE_SEND"
            elif uncertain:
                row.state, row.reason = "blocked", f"UNKNOWN_DELIVERY:{uncertain[-1].id}"
            elif done and done[-1].result_artifact_id:
                row.state, row.reason = "reused", f"reused:{done[-1].id}"
                row.result_artifact_id = done[-1].result_artifact_id
            elif receipt_only:
                row.state, row.reason = "blocked", "RETRY_RECEIPT_UNAVAILABLE"
            s.add(row)
            s.flush()
            if not active:
                return Begin(row.id, blocked="CANCELLED_BEFORE_SEND")
            if row.state == "blocked":
                return Begin(row.id, blocked=_blocked_code(row))
            if row.state == "reused":
                return Begin(row.id, row.result_artifact_id, done[-1].id)
            return Begin(row.id)

    def _update(self, lease: Lease, inv_id: str, **values: Any) -> None:
        with self.db.tenant_session(lease.scope) as s:
            if not _active(s, lease):
                raise LateResult(lease.item_id)
            row = s.scalar(
                select(Invocation).where(
                    Invocation.id == inv_id,
                    Invocation.tenant_id == lease.scope.tenant_id,
                    Invocation.job_id == lease.job_id,
                    Invocation.work_item_id == lease.item_id,
                    Invocation.attempt == lease.attempt,
                    Invocation.node_id == lease.node_id,
                )
            )
            allowed = {
                "sent": ("intent",),
                "succeeded": ("intent",) if values.get("delivery") == "cache" else ("sent",),
                "failed": OPEN,
                "unknown_delivery": ("sent",),
            }
            if row is None or row.state not in allowed[values["state"]]:
                raise LateResult(lease.item_id)
            if values["state"] == "sent" and row.tool == "ocr.recognize":
                # Preparation may precede a second page. Recheck permissions at
                # the durable send boundary, without charging another grant.
                job = s.get(Job, lease.job_id)
                if job is None:
                    raise LateResult(lease.item_id)
                denied = Broker.access_denial(
                    s, job, lease.scope.tenant_id, lease.payload.get("authorization_epoch")
                )
                if denied:
                    raise ToolDenied(denied)
            for k, v in values.items():
                setattr(row, k, v)
            row.updated_at = now()

    def fenced(self, lease: Lease) -> bool:
        with self.db.tenant_session(lease.scope) as s:
            return not _active(s, lease)

    def cached(self, lease: Lease, inv_id: str, artifact_id: str, inputs: list[str]) -> None:
        """A scoped cache read creates no transport receipt or billable send."""
        self._update(
            lease,
            inv_id,
            state="succeeded",
            delivery="cache",
            result_artifact_id=artifact_id,
            materialized=inputs,
            billable_units=0,
        )

    def sent(self, lease: Lease, inv_id: str, wire_digest: str, materialized: list[str]) -> None:
        """Observation receipt (FR-37.5): exactly what this call was given, recorded before sending."""
        self._update(lease, inv_id, state="sent", wire_digest=wire_digest, materialized=materialized)

    def succeeded(self, lease: Lease, inv_id: str, result_artifact_id: str, units: int) -> None:
        self._update(
            lease,
            inv_id,
            state="succeeded",
            result_artifact_id=result_artifact_id,
            billable_units=units,
        )

    def failed(self, lease: Lease, inv_id: str, reason: str, units: int) -> None:
        self._update(lease, inv_id, state="failed", reason=reason[:120], billable_units=units)

    def unknown(self, lease: Lease, inv_id: str, reason: str, units: int) -> None:
        self._update(lease, inv_id, state="unknown_delivery", reason=reason[:120], billable_units=units)

    def rows(self, scope: TenantScope, job_id: str) -> list[Invocation]:
        with self.db.tenant_session(scope) as s:
            out = (
                s.execute(
                    select(Invocation)
                    .join(Job, Job.id == Invocation.job_id)
                    .options(with_expression(Invocation.receipt_workspace, Job.workspace_id))
                    .where(
                        Invocation.job_id == job_id,
                        Job.workspace_id == scope.workspace_id,
                        Job.tenant_id == scope.tenant_id,
                    )
                    .order_by(Invocation.created_at, Invocation.id)
                )
                .scalars()
                .all()
            )
            s.expunge_all()
            return list(out)
