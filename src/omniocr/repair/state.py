"""Repair resource state and stop conditions (FR-15.3).

* at most ``rounds_per_roi`` attempts per diagnosis (default 2) and the mode's per-page call cap
  minus the calls recognition already used;
* an identical action+input+config fingerprint never runs twice;
* a wall-clock bound; cancellation is checked by the caller before every attempt;
* a call is charged as soon as it may have been sent - cancellation never refunds it."""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

EXIT_REASONS = frozenset(
    {
        "no_diagnoses",
        "evidence_sufficient",
        "no_improvement",
        "budget_exhausted",
        "unrecoverable",
        "human_review",
        "deadline",
    }
)


def fingerprint(action: str, engine: str | None, roi: Any, input_sha: str, config: dict[str, Any]) -> str:
    body = {"a": action, "e": engine, "roi": roi, "in": input_sha, "cfg": config}
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()


@dataclass
class RepairBudget:
    page_cap: dict[int, int]  # remaining calls per page
    rounds_per_roi: int = 2
    wall_s: float = 300.0
    clock: Callable[[], float] = time.monotonic
    started: float = field(default=0.0)
    rounds: dict[str, int] = field(default_factory=dict)
    seen: set[str] = field(default_factory=set)
    charged: int = 0

    def __post_init__(self) -> None:
        self.started = self.clock()

    def check(self, diagnosis_id: str, page: int, fp: str, cost_calls: int) -> str | None:
        """Reason the attempt may not run, or None. Does not charge."""
        if self.clock() - self.started > self.wall_s:
            return "deadline"
        if fp in self.seen:
            return "duplicate_fingerprint"
        if self.rounds.get(diagnosis_id, 0) >= self.rounds_per_roi:
            return "roi_rounds_exhausted"
        if self.page_cap.get(page, 0) < cost_calls:
            return "page_budget_exhausted"
        return None

    def charge(self, diagnosis_id: str, page: int, fp: str, cost_calls: int) -> None:
        """Charge before sending; never refunded (a sent request may have been processed)."""
        self.seen.add(fp)
        self.rounds[diagnosis_id] = self.rounds.get(diagnosis_id, 0) + 1
        self.page_cap[page] = self.page_cap.get(page, 0) - cost_calls
        self.charged += cost_calls
