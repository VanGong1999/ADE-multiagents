"""Durable DB-backed work queue with leases, epoch fencing, budgets, events and outbox (ADR-0005)."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from threading import Event, Thread
from typing import Any

from sqlalchemy import func, select, text, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from omniocr.domain.ids import TenantScope, new_id
from omniocr.domain.states import JobStatus, NodeStatus, check_job_transition
from omniocr.storage.db import Database, is_pg
from omniocr.storage.models import BudgetEntry, Invocation, Job, JobEvent, Outbox, WorkItem


def now() -> datetime:
    return datetime.now(UTC)


class BudgetExceeded(RuntimeError):
    pass


class LateResult(RuntimeError):
    """A completion arrived after its lease was fenced (expired, cancelled or stolen)."""


@dataclass(frozen=True)
class Lease:
    item_id: str
    job_id: str
    node_id: str
    stage: str
    attempt: int
    epoch: int
    scope: TenantScope
    payload: dict[str, Any]


@dataclass(frozen=True)
class Caps:
    """Running-item limits already reduced to the smallest of platform/tenant/workspace (FR-22.3)."""

    tenant_running: int | None = None
    workspace_running: int | None = None


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def close_unfinished_calls(s: Session, item_id: str, cause: str) -> None:
    """Called with the attempt locked. Never replace an already recorded outcome."""
    for call in s.scalars(
        select(Invocation).where(Invocation.work_item_id == item_id, Invocation.state.in_(("intent", "sent")))
    ):
        if call.delivery == "remote" and call.state == "sent":
            call.state = "unknown_delivery"
            call.billable_units = max(1, call.billable_units)
        else:
            call.state = "abandoned"
        call.reason = cause
        call.updated_at = now()


def tenant_lock(s: Session, tenant_id: str, purpose: str) -> None:
    """Serialise a tenant's count-then-act section. SQLite transactions already start with
    BEGIN IMMEDIATE; PostgreSQL READ COMMITTED would let two claimers both see the old count."""
    bind = s.get_bind()
    if bind.dialect.name == "postgresql":
        s.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": f"{purpose}:{tenant_id}"}
        )


def system_scope(tenant_id: str) -> TenantScope:
    return TenantScope(tenant_id, "", "system:dispatcher", frozenset({"system"}))


# ---------------------------------------------------------------- events, outbox, budget


def emit(s: Session, tenant_id: str, job_id: str, kind: str, payload: dict[str, Any] | None = None) -> int:
    seq = (s.execute(select(func.max(JobEvent.seq)).where(JobEvent.job_id == job_id)).scalar() or 0) + 1
    s.add(JobEvent(tenant_id=tenant_id, job_id=job_id, seq=seq, kind=kind, payload=payload or {}))
    s.flush()
    return seq


def add_effect(
    s: Session, tenant_id: str, job_id: str, effect_key: str, kind: str, payload: dict[str, Any]
) -> bool:
    """Register a side effect exactly once; returns False if it already exists."""
    exists = s.execute(select(Outbox.id).where(Outbox.effect_key == effect_key)).scalar_one_or_none()
    if exists:
        return False
    s.add(
        Outbox(
            id=new_id("obx"),
            tenant_id=tenant_id,
            job_id=job_id,
            effect_key=effect_key,
            kind=kind,
            payload=payload,
        )
    )
    s.flush()
    return True


def _ledger(s: Session, job_id: str) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = {}
    for e in s.execute(select(BudgetEntry).where(BudgetEntry.job_id == job_id)).scalars():
        out.setdefault(e.ref, {})[e.entry_kind] = e.units
    return out


def budget_outstanding(s: Session, job_id: str) -> int:
    total = 0
    for kinds in _ledger(s, job_id).values():
        if "settle" in kinds:
            total += kinds["settle"]
        elif "reserve" in kinds and "release" not in kinds:
            total += kinds["reserve"]
    return total


def reserve(s: Session, job: Job, ref: str, units: int) -> None:
    """Serialize reservations per job: the job row lock makes check-then-insert atomic on PostgreSQL;
    SQLite sessions already hold the database write lock (BEGIN IMMEDIATE)."""
    s.execute(select(Job.id).where(Job.tenant_id == job.tenant_id, Job.id == job.id).with_for_update())
    led = _ledger(s, job.id)
    if "reserve" in led.get(ref, {}):
        return
    if budget_outstanding(s, job.id) + units > job.budget_units:
        raise BudgetExceeded(f"{ref}: {units} units exceeds remaining budget")
    s.add(
        BudgetEntry(
            id=new_id("bud"),
            tenant_id=job.tenant_id,
            job_id=job.id,
            entry_kind="reserve",
            units=units,
            ref=ref,
        )
    )
    s.flush()


def settle(s: Session, job: Job, ref: str, units: int) -> None:
    led = _ledger(s, job.id).get(ref, {})
    if "settle" in led or "release" in led:
        return
    s.add(
        BudgetEntry(
            id=new_id("bud"),
            tenant_id=job.tenant_id,
            job_id=job.id,
            entry_kind="settle",
            units=min(units, led.get("reserve", units)),
            ref=ref,
        )
    )
    s.flush()


def release(s: Session, job: Job, ref: str) -> None:
    led = _ledger(s, job.id).get(ref, {})
    if "reserve" not in led or "settle" in led or "release" in led:
        return
    s.add(
        BudgetEntry(
            id=new_id("bud"), tenant_id=job.tenant_id, job_id=job.id, entry_kind="release", units=0, ref=ref
        )
    )
    s.flush()


# ---------------------------------------------------------------- job status helpers


def set_job_status(s: Session, job: Job, new: JobStatus, error_code: str | None = None) -> None:
    cur = JobStatus(job.status)
    if cur == new:
        return
    check_job_transition(cur, new)
    job.status = new.value
    job.version += 1
    job.updated_at = now()
    if error_code:
        job.error_code = error_code
    emit(s, job.tenant_id, job.id, f"job.{new.value}", {"error_code": error_code} if error_code else {})


def enqueue_nodes(s: Session, job: Job, nodes: Iterable[tuple[str, str, list[str], dict[str, Any]]]) -> None:
    for node_id, stage, deps, payload in nodes:
        s.add(
            WorkItem(
                id=new_id("wi"),
                tenant_id=job.tenant_id,
                job_id=job.id,
                node_id=node_id,
                stage=stage,
                status=(NodeStatus.PENDING if deps else NodeStatus.READY).value,
                depends_on=deps,
                payload=payload,
            )
        )
    s.flush()


# ---------------------------------------------------------------- queue


class WorkQueue:
    def __init__(
        self, db: Database, owner: str, lease_seconds: float = 60.0, caps: Caps | None = None
    ) -> None:
        self.db = db
        self.owner = owner
        self.lease = timedelta(seconds=lease_seconds)
        self.caps = caps or Caps()
        self._rr = 0
        self.deferred: dict[str, int] = {"tenant": 0, "workspace": 0}

    def tenants_with_work(self) -> list[str]:
        ts = now()
        with self.db.system_session() as s:
            if is_pg(self.db.engine):
                rows = s.execute(text("SELECT * FROM omniocr_ready_tenants(:n)"), {"n": ts}).scalars().all()
            else:
                rows = (
                    s.execute(
                        select(WorkItem.tenant_id)
                        .where(
                            ((WorkItem.status == NodeStatus.READY.value) & (WorkItem.available_at <= ts))
                            | (
                                (WorkItem.status == NodeStatus.RUNNING.value)
                                & (WorkItem.lease_expires_at < ts)
                            )
                        )
                        .distinct()
                    )
                    .scalars()
                    .all()
                )
        return sorted(str(r) for r in rows)

    def claim(self) -> Lease | None:
        """Round-robin over tenants with ready work, then claim the oldest ready item atomically."""
        tenants = self.tenants_with_work()
        if not tenants:
            return None
        for i in range(len(tenants)):
            tenant = tenants[(self._rr + i) % len(tenants)]
            lease = self._claim_in_tenant(tenant)
            if lease is not None:
                self._rr = (self._rr + i + 1) % max(1, len(tenants))
                return lease
        return None

    def _claim_in_tenant(self, tenant_id: str) -> Lease | None:
        scope = system_scope(tenant_id)
        ts = now()
        with self.db.tenant_session(scope) as s:
            if self.caps.tenant_running is not None or self.caps.workspace_running is not None:
                tenant_lock(s, tenant_id, "claim")
            if self.caps.tenant_running is not None and (
                self._running(s, tenant_id, None) >= self.caps.tenant_running
            ):
                self.deferred["tenant"] += 1
                return None
            stmt = (
                select(WorkItem)
                .where(
                    WorkItem.tenant_id == tenant_id,
                    WorkItem.status == NodeStatus.READY.value,
                    WorkItem.available_at <= ts,
                )
                .order_by(WorkItem.created_at, WorkItem.id)
                .limit(5)
            )
            if is_pg(self.db.engine):
                stmt = stmt.with_for_update(skip_locked=True)
            for item in s.execute(stmt).scalars().all():
                job = s.execute(
                    select(Job).where(Job.tenant_id == tenant_id, Job.id == item.job_id)
                ).scalar_one()
                if JobStatus(job.status) in (JobStatus.CANCELLING, JobStatus.CANCELLED):
                    item.status = NodeStatus.CANCELLED.value
                    continue
                if JobStatus(job.status).terminal:
                    item.status = NodeStatus.SKIPPED.value
                    continue
                if job.deadline_at is not None and _aware(job.deadline_at) <= now():
                    self._stop_job(s, job, "JOB_DEADLINE_EXCEEDED")
                    continue
                if self.caps.workspace_running is not None and (
                    self._running(s, tenant_id, job.workspace_id) >= self.caps.workspace_running
                ):
                    self.deferred["workspace"] += 1
                    continue
                seen = item.lease_epoch
                res = s.execute(
                    update(WorkItem)
                    .where(
                        WorkItem.id == item.id,
                        WorkItem.status == NodeStatus.READY.value,
                        WorkItem.lease_epoch == seen,
                    )
                    .values(
                        status=NodeStatus.RUNNING.value,
                        lease_owner=self.owner,
                        lease_expires_at=ts + self.lease,
                        lease_epoch=seen + 1,
                        updated_at=ts,
                    )
                )
                if res.rowcount != 1:  # type: ignore[attr-defined]
                    continue
                if JobStatus(job.status) == JobStatus.QUEUED:
                    set_job_status(s, job, JobStatus.RUNNING)
                emit(s, tenant_id, job.id, "node.started", {"node_id": item.node_id, "attempt": item.attempt})
                ws_scope = TenantScope(
                    tenant_id, job.workspace_id, f"worker:{self.owner}", frozenset({"system"})
                )
                return Lease(
                    item.id,
                    job.id,
                    item.node_id,
                    item.stage,
                    item.attempt,
                    seen + 1,
                    ws_scope,
                    dict(item.payload),
                )
        return None

    @staticmethod
    def _running(s: Session, tenant_id: str, workspace_id: str | None) -> int:
        """Running items count against the cap until fenced, even with an expired lease: the old worker
        may still be executing until the watchdog bumps the epoch."""
        q = (
            select(func.count())
            .select_from(WorkItem)
            .where(WorkItem.tenant_id == tenant_id, WorkItem.status == NodeStatus.RUNNING.value)
        )
        if workspace_id is not None:
            q = q.join(Job, (Job.tenant_id == WorkItem.tenant_id) & (Job.id == WorkItem.job_id)).where(
                Job.workspace_id == workspace_id
            )
        return int(s.execute(q).scalar_one())

    def _active(self, s: Session, lease: Lease) -> Any:
        # Sample the clock after acquiring SQLite's write lock or PostgreSQL's row lock.
        if is_pg(self.db.engine):
            s.execute(
                select(WorkItem.id)
                .where(WorkItem.id == lease.item_id, WorkItem.tenant_id == lease.scope.tenant_id)
                .with_for_update()
            )
        else:
            s.connection()
        ts = now()
        active_job = (
            select(Job.id)
            .where(
                Job.id == lease.job_id,
                Job.tenant_id == lease.scope.tenant_id,
                Job.workspace_id == lease.scope.workspace_id,
                Job.status == JobStatus.RUNNING.value,
                Job.cancel_requested_at.is_(None),
                Job.deadline_at.is_(None) | (Job.deadline_at > ts),
            )
            .exists()
        )
        return (
            (WorkItem.id == lease.item_id)
            & (WorkItem.job_id == lease.job_id)
            & (WorkItem.tenant_id == lease.scope.tenant_id)
            & (WorkItem.node_id == lease.node_id)
            & (WorkItem.stage == lease.stage)
            & (WorkItem.attempt == lease.attempt)
            & (WorkItem.lease_epoch == lease.epoch)
            & (WorkItem.lease_owner == self.owner)
            & (WorkItem.status == NodeStatus.RUNNING.value)
            & (WorkItem.lease_expires_at > ts)
            & active_job
        )

    def require_active(self, s: Session, lease: Lease) -> None:
        """Guard an effect with the same locked predicate as final publication."""
        if s.scalar(select(WorkItem.id).where(self._active(s, lease))) is None:
            raise LateResult(lease.item_id)

    def heartbeat(self, lease: Lease) -> bool:
        with self.db.tenant_session(lease.scope) as s:
            res = s.execute(
                update(WorkItem)
                .where(self._active(s, lease))
                .values(lease_expires_at=now() + self.lease)
                .execution_options(synchronize_session=False)
            )
            return bool(res.rowcount)  # type: ignore[attr-defined]

    @contextmanager
    def maintain(self, lease: Lease) -> Iterator[None]:
        """Renew only while executing this attempt. Each tick owns its DB session."""
        stop = Event()

        def renew() -> None:
            while not stop.wait(max(0.01, self.lease.total_seconds() / 3)):
                try:
                    if not self.heartbeat(lease):
                        return
                except SQLAlchemyError:
                    # The next tick may retry only while the original lease is valid.
                    continue

        worker = Thread(target=renew, daemon=True, name="ocr-lease")
        worker.start()
        try:
            yield
        finally:
            stop.set()
            worker.join()

    def is_cancelled(self, lease: Lease) -> bool:
        with self.db.tenant_session(lease.scope) as s:
            return s.scalar(select(WorkItem.id).where(self._active(s, lease))) is None

    def complete(
        self,
        lease: Lease,
        status: NodeStatus,
        result: dict[str, Any] | None = None,
        error_code: str | None = None,
        session_hook: Any = None,
    ) -> None:
        """Fenced completion. ``session_hook(session, job)`` runs inside the same transaction and is the
        only place stage results become durable, so a fenced (late) completion has no effect at all."""
        with self.db.tenant_session(lease.scope) as s:
            res = s.execute(
                update(WorkItem)
                .where(self._active(s, lease))
                .execution_options(synchronize_session=False)
                .values(
                    status=status.value,
                    result=result,
                    error_code=error_code,
                    lease_expires_at=None,
                    updated_at=now(),
                )
            )
            if res.rowcount != 1:  # type: ignore[attr-defined]
                raise LateResult(lease.item_id)
            job = s.execute(
                select(Job).where(Job.tenant_id == lease.scope.tenant_id, Job.id == lease.job_id)
            ).scalar_one()
            if status == NodeStatus.FAILED:
                close_unfinished_calls(s, lease.item_id, "ATTEMPT_FAILED")
            if session_hook is not None:
                session_hook(s, job)
            emit(
                s,
                job.tenant_id,
                job.id,
                f"node.{status.value}",
                {"node_id": lease.node_id, "attempt": lease.attempt, "error_code": error_code},
            )
            if status in (NodeStatus.SUCCEEDED, NodeStatus.PARTIAL, NodeStatus.SKIPPED):
                self._promote(s, job)
            elif status == NodeStatus.FAILED:
                self._retry_or_fail(s, job, lease, error_code)

    def record_late(self, lease: Lease, note: str) -> None:
        with self.db.tenant_session(lease.scope) as s:
            emit(
                s,
                lease.scope.tenant_id,
                lease.job_id,
                "node.late_result_ignored",
                {
                    "node_id": lease.node_id,
                    "attempt": lease.attempt,
                    "epoch": lease.epoch,
                    "code": "STALE_LEASE",
                    "note": note,
                },
            )

    def _promote(self, s: Session, job: Job) -> None:
        items = s.execute(select(WorkItem).where(WorkItem.job_id == job.id)).scalars().all()
        latest: dict[str, WorkItem] = {}
        for it in items:
            if it.node_id not in latest or it.attempt > latest[it.node_id].attempt:
                latest[it.node_id] = it
        done = {
            n
            for n, it in latest.items()
            if it.status in (NodeStatus.SUCCEEDED.value, NodeStatus.PARTIAL.value, NodeStatus.SKIPPED.value)
        }
        # FR-38.2: a node's dependents wait until every appended successor of it has settled; an optional
        # successor that failed is settled (its targets stay missing), never a reason to fail the job.
        unsettled = {
            it.payload.get("successor_of")
            for it in latest.values()
            if it.payload.get("successor_of")
            and it.node_id not in done
            and not (it.status == NodeStatus.FAILED.value and it.payload.get("required") is False)
        }
        for it in latest.values():
            waiting = unsettled - {it.payload.get("successor_of")}
            if it.status == NodeStatus.PENDING.value and set(it.depends_on) <= done - waiting:
                it.status = NodeStatus.READY.value
                it.available_at = now() + timedelta(seconds=float(it.payload.get("delay_s") or 0))

    def _retry_or_fail(self, s: Session, job: Job, lease: Lease, error_code: str | None) -> None:
        item = s.execute(select(WorkItem).where(WorkItem.id == lease.item_id)).scalar_one()
        retryable = error_code not in NON_RETRYABLE
        # A successor already is the one bounded page retry. Only a worker loss
        # can re-open its envelope, never a provider or authorization failure.
        if item.stage == "recognize" and item.node_id != item.stage:
            retryable = error_code == "LEASE_EXPIRED" and item.attempt == 1
        if retryable and item.attempt < item.max_attempts and JobStatus(job.status) == JobStatus.RUNNING:
            s.add(
                WorkItem(
                    id=new_id("wi"),
                    tenant_id=job.tenant_id,
                    job_id=job.id,
                    node_id=item.node_id,
                    stage=item.stage,
                    status=NodeStatus.READY.value,
                    attempt=item.attempt + 1,
                    max_attempts=item.max_attempts,
                    depends_on=item.depends_on,
                    payload=item.payload,
                    available_at=now() + timedelta(seconds=0.05 * 2**item.attempt),
                )
            )
            emit(
                s,
                job.tenant_id,
                job.id,
                "node.retry_scheduled",
                {"node_id": item.node_id, "attempt": item.attempt + 1},
            )
            return
        if item.payload.get("required") is False and JobStatus(job.status) == JobStatus.RUNNING:
            emit(
                s,
                job.tenant_id,
                job.id,
                "node.optional_failed",
                {"node_id": item.node_id, "attempt": item.attempt, "error_code": error_code},
            )
            self._promote(s, job)
            return
        self._fail_job(s, job, error_code or "NODE_FAILED")

    def _fail_job(self, s: Session, job: Job, code: str) -> None:
        for it in s.scalars(
            select(WorkItem)
            .where(WorkItem.job_id == job.id)
            .execution_options(populate_existing=True)
            .with_for_update()
        ):
            if it.status in (NodeStatus.PENDING.value, NodeStatus.READY.value):
                it.status = NodeStatus.SKIPPED.value
            elif it.status == NodeStatus.RUNNING.value:
                close_unfinished_calls(s, it.id, code)
                it.status = NodeStatus.CANCELLED.value
                it.lease_epoch += 1
                it.lease_expires_at = None
        if JobStatus(job.status) in (JobStatus.RUNNING, JobStatus.QUEUED):
            set_job_status(s, job, JobStatus.FAILED, code)
        for ref, kinds in _ledger(s, job.id).items():
            if "settle" not in kinds:
                release(s, job, ref)

    def _stop_job(self, s: Session, job: Job, code: str) -> bool:
        """Stop a job for a runtime reason: fence running attempts so late completions are void."""
        # Lock attempts before the job, as in complete(). A concurrent completion or
        # cancellation may have won since the sweeper collected its candidate jobs.
        s.scalars(select(WorkItem.id).where(WorkItem.job_id == job.id).with_for_update()).all()
        s.refresh(job, with_for_update=True)
        if job.status not in ACTIVE_JOB_STATES:
            return False
        if code == "JOB_DEADLINE_EXCEEDED" and (job.deadline_at is None or _aware(job.deadline_at) > now()):
            return False
        if code == "NO_PROGRESS" and s.scalar(
            select(WorkItem.id).where(
                WorkItem.job_id == job.id,
                WorkItem.status.in_((NodeStatus.READY.value, NodeStatus.RUNNING.value)),
            )
        ):
            return False
        emit(s, job.tenant_id, job.id, "job.stopped", {"code": code})
        self._fail_job(s, job, code)
        return True

    # ------------------------------------------------------------ watchdog

    def active_tenants(self) -> list[str]:
        with self.db.system_session() as s:
            if is_pg(self.db.engine):
                rows = s.execute(text("SELECT * FROM omniocr_active_tenants()")).scalars().all()
            else:
                rows = (
                    s.execute(select(Job.tenant_id).where(Job.status.in_(ACTIVE_JOB_STATES)).distinct())
                    .scalars()
                    .all()
                )
        return sorted(str(r) for r in rows)

    def sweep(self, stall_after: timedelta = timedelta(seconds=120)) -> list[tuple[str, str]]:
        """Stop this system's own jobs that passed their deadline or can no longer progress: active, yet
        no attempt is ready or running and nothing happened for ``stall_after``. Never touches anything
        outside OmniOCR's tables (FR-27.4)."""
        stopped: list[tuple[str, str]] = []
        ts = now()
        for tenant in self.active_tenants():
            with self.db.tenant_session(system_scope(tenant)) as s:
                jobs = (
                    s.execute(select(Job).where(Job.tenant_id == tenant, Job.status.in_(ACTIVE_JOB_STATES)))
                    .scalars()
                    .all()
                )
                for job in jobs:
                    code = self._stop_code(s, job, ts, stall_after)
                    if code is not None and self._stop_job(s, job, code):
                        stopped.append((job.id, code))
        return stopped

    def _stop_code(self, s: Session, job: Job, ts: datetime, stall_after: timedelta) -> str | None:
        if job.deadline_at is not None and _aware(job.deadline_at) <= ts:
            return "JOB_DEADLINE_EXCEEDED"
        latest: dict[str, WorkItem] = {}
        for it in s.execute(select(WorkItem).where(WorkItem.job_id == job.id)).scalars():
            if it.node_id not in latest or it.attempt > latest[it.node_id].attempt:
                latest[it.node_id] = it
        if any(it.status in (NodeStatus.READY.value, NodeStatus.RUNNING.value) for it in latest.values()):
            return None
        last = s.execute(select(func.max(JobEvent.created_at)).where(JobEvent.job_id == job.id)).scalar_one()
        if last is not None and ts - _aware(last) < stall_after:
            return None
        return "NO_PROGRESS"

    def watchdog(self) -> int:
        """Recover expired leases of this system's own work items only."""
        recovered = 0
        ts = now()
        for tenant in self.tenants_with_work():
            with self.db.tenant_session(system_scope(tenant)) as s:
                expired = (
                    s.execute(
                        select(WorkItem).where(
                            WorkItem.tenant_id == tenant,
                            WorkItem.status == NodeStatus.RUNNING.value,
                            WorkItem.lease_expires_at < ts,
                        )
                    )
                    .scalars()
                    .all()
                )
                for it in expired:
                    job = s.execute(select(Job).where(Job.id == it.job_id)).scalar_one()
                    if job.deadline_at is not None and _aware(job.deadline_at) <= ts:
                        recovered += int(self._stop_job(s, job, "JOB_DEADLINE_EXCEEDED"))
                        continue
                    seen = it.lease_epoch
                    res = s.execute(
                        update(WorkItem)
                        .where(
                            WorkItem.id == it.id,
                            WorkItem.lease_epoch == seen,
                            WorkItem.status == NodeStatus.RUNNING.value,
                            WorkItem.lease_expires_at < ts,
                        )
                        .execution_options(synchronize_session="fetch")
                        .values(
                            status=NodeStatus.FAILED.value,
                            error_code="LEASE_EXPIRED",
                            lease_epoch=seen + 1,
                            lease_expires_at=None,
                        )
                    )
                    if res.rowcount != 1:  # type: ignore[attr-defined]
                        continue
                    close_unfinished_calls(s, it.id, "LEASE_EXPIRED")
                    emit(
                        s,
                        tenant,
                        job.id,
                        "node.lease_expired",
                        {"node_id": it.node_id, "attempt": it.attempt},
                    )
                    fake = Lease(
                        it.id, job.id, it.node_id, it.stage, it.attempt, seen + 1, system_scope(tenant), {}
                    )
                    self._retry_or_fail(s, job, fake, "LEASE_EXPIRED")
                    recovered += 1
        return recovered


ACTIVE_JOB_STATES = (JobStatus.QUEUED.value, JobStatus.RUNNING.value)

NON_RETRYABLE = {
    "STALE_SPLIT",
    "PUBLISH_BLOCKED",
    "ALL_ENGINES_REJECTED",
    "ENGINE_MEMORY_LIMIT",
    "SANDBOX_PROTOCOL_VIOLATION",
    "PDF_CORRUPT",
    "IMAGE_CORRUPT",
    "IMAGE_TOO_LARGE",
    "PIXEL_BUDGET_EXCEEDED",
    "DOCUMENT_PIXEL_BUDGET_EXCEEDED",
    "PASSWORD_REQUIRED",
    "UNSUPPORTED_MEDIA",
    "TOO_MANY_PAGES",
    "BUDGET_EXHAUSTED",
    "POLICY_DENIED",
    "INVALID_PLAN",
    "INVALID_OPTIONS",
    "INVALID_HANDOFF",
    "AGENT_SPEC_DRIFT",
    "DOCUMENT_DELETED",
    "EVIDENCE_NO_LONGER_ACCESSIBLE",
    "CONTEXT_REQUIRED_UNIT_TOO_LARGE",
    "CONTEXT_BUDGET_EXHAUSTED",
    "CONTEXT_ACCESS_DENIED",
    "CONTEXT_AUTHORITY_ESCALATION",
    "CONTEXT_LAYER_MISMATCH",
}


def cancel_job(db: Database, scope: TenantScope, job_id: str) -> JobStatus:
    """Cancel: fence every running attempt, cancel queued work, release unsettled budget."""
    with db.tenant_session(scope) as s:
        job = s.execute(
            select(Job).where(
                Job.tenant_id == scope.tenant_id, Job.workspace_id == scope.workspace_id, Job.id == job_id
            )
        ).scalar_one_or_none()
        if job is None:
            raise LookupError(job_id)
        return cancel_loaded_job(s, job)


def cancel_loaded_job(s: Session, job: Job) -> JobStatus:
    """Fence an already authorized job inside the caller's transaction."""
    cur = JobStatus(job.status)
    if cur.terminal or cur == JobStatus.CANCELLING:
        return cur
    job.cancel_requested_at = now()
    for it in s.scalars(select(WorkItem).where(WorkItem.job_id == job.id).with_for_update()):
        if it.status in (NodeStatus.PENDING.value, NodeStatus.READY.value, NodeStatus.RUNNING.value):
            if it.status == NodeStatus.RUNNING.value:
                close_unfinished_calls(s, it.id, "JOB_CANCELLED")
            it.status = NodeStatus.CANCELLED.value
            it.lease_epoch += 1
            it.lease_expires_at = None
    for ref, kinds in _ledger(s, job.id).items():
        if "settle" not in kinds:
            release(s, job, ref)
    if cur == JobStatus.RUNNING:
        set_job_status(s, job, JobStatus.CANCELLING)
    set_job_status(s, job, JobStatus.CANCELLED)
    return JobStatus.CANCELLED
