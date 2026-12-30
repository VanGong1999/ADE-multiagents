"""NFR-06 operational metrics with bounded label sets, plus threshold alerts.

Process counters cover stage executions and rendered pixels, labelled by tenant, stage, outcome and
error code (bounded by MAX_SERIES; overflow is counted, never silently grown); a caller only ever reads
its own tenant's series. HTTP requests are logged, not exported. Queue depth, job outcomes, retries,
review rate and budget exhaustion are read from the tenant's own rows, so one tenant never sees
another's load. Accuracy (CER) is deliberately absent: it only comes from labelled evaluation runs.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from omniocr.storage.models import Job, ReviewItem, WorkItem, utcnow

MAX_SERIES = 512


@dataclass(frozen=True)
class AlertPolicy:
    error_rate: float = 0.05
    min_samples: int = 20
    queue_watermark: float = 0.8
    window_minutes: int = 60


class Registry:
    """At most ``MAX_SERIES`` series; when full the least recently updated series is evicted (counted in
    ``evicted``) so a new or active tenant is never starved by stale ones."""

    def __init__(self, max_series: int = MAX_SERIES) -> None:
        self._lock = threading.Lock()
        self._max = max_series
        self._counts: OrderedDict[tuple[str, tuple[tuple[str, str], ...]], int] = OrderedDict()
        self._sums: dict[tuple[str, tuple[tuple[str, str], ...]], float] = {}
        self.evicted = 0

    def observe(self, name: str, value: float | None = None, **labels: str) -> None:
        key = (name, tuple(sorted(labels.items())))
        with self._lock:
            if key in self._counts:
                self._counts.move_to_end(key)
            elif len(self._counts) >= self._max:
                old, _ = self._counts.popitem(last=False)
                self._sums.pop(old, None)
                self.evicted += 1
            self._counts[key] = self._counts.get(key, 0) + 1
            if value is not None:
                self._sums[key] = self._sums.get(key, 0.0) + value

    def snapshot(self, tenant_id: str) -> list[dict[str, Any]]:
        with self._lock:
            out = []
            for (n, lbl), c in sorted(self._counts.items()):
                labels = dict(lbl)
                if labels.pop("tenant", None) != tenant_id:
                    continue
                out.append({"name": n, "labels": labels, "count": c, "sum": self._sums.get((n, lbl))})
            return out


REGISTRY = Registry()


def _tally(rows: Any) -> dict[Any, int]:
    return {r[0]: int(r[1]) for r in rows}


def tenant_metrics(
    s: Session,
    tenant_id: str,
    capacity: int,
    breakers: dict[str, str],
    policy: AlertPolicy = AlertPolicy(),
) -> dict[str, Any]:
    since = utcnow() - timedelta(minutes=policy.window_minutes)
    items = _tally(
        s.execute(
            select(WorkItem.status, func.count())
            .where(WorkItem.tenant_id == tenant_id)
            .group_by(WorkItem.status)
        ).all()
    )
    jobs_active = (
        s.execute(
            select(func.count())
            .select_from(Job)
            .where(Job.tenant_id == tenant_id, Job.status.in_(("queued", "running", "cancelling")))
        ).scalar()
        or 0
    )
    finished = _tally(
        s.execute(
            select(Job.status, func.count())
            .where(
                Job.tenant_id == tenant_id,
                Job.updated_at >= since,
                Job.status.in_(("succeeded", "partial", "failed", "cancelled")),
            )
            .group_by(Job.status)
        ).all()
    )
    errors = _tally(
        s.execute(
            select(Job.error_code, func.count())
            .where(Job.tenant_id == tenant_id, Job.updated_at >= since, Job.status == "failed")
            .group_by(Job.error_code)
        ).all()
    )
    retries = (
        s.execute(
            select(func.count())
            .select_from(WorkItem)
            .where(WorkItem.tenant_id == tenant_id, WorkItem.attempt > 1, WorkItem.updated_at >= since)
        ).scalar()
        or 0
    )
    reviewed_jobs = (
        s.execute(
            select(func.count(func.distinct(ReviewItem.job_id))).where(
                ReviewItem.tenant_id == tenant_id, ReviewItem.created_at >= since
            )
        ).scalar()
        or 0
    )
    done = sum(finished.values())
    failed = finished.get("failed", 0)
    error_rate = failed / done if done else None
    watermark = jobs_active / capacity if capacity else None
    alerts = []
    if error_rate is not None and done >= policy.min_samples and error_rate > policy.error_rate:
        alerts.append(
            {"alert": "job_error_rate", "value": round(error_rate, 4), "threshold": policy.error_rate}
        )
    if watermark is not None and watermark > policy.queue_watermark:
        alerts.append(
            {"alert": "queue_watermark", "value": round(watermark, 4), "threshold": policy.queue_watermark}
        )
    alerts += [{"alert": "circuit_open", "engine": e} for e, st in sorted(breakers.items()) if st == "open"]
    return {
        "window_minutes": policy.window_minutes,
        "queue": {
            "ready": items.get("ready", 0),
            "running": items.get("running", 0),
            "pending": items.get("pending", 0),
            "active_jobs": jobs_active,
            "capacity": capacity,
            "watermark": watermark,
        },
        "jobs": {"finished": done, "by_status": finished, "error_rate": error_rate, "samples": done},
        "errors": {str(k or "UNKNOWN"): v for k, v in errors.items()},
        "budget_exhausted": errors.get("BUDGET_EXHAUSTED", 0),
        "retries": retries,
        "review_rate": reviewed_jobs / done if done else None,
        "circuits": breakers,
        "alerts": alerts,
        "policy": {
            "error_rate": policy.error_rate,
            "min_samples": policy.min_samples,
            "queue_watermark": policy.queue_watermark,
        },
    }
