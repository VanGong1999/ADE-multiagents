"""Cross-process usage ledger for a live-egress approval (calls and estimated cost).

Per-database quota rows reset with every fresh test database, so the approval budget is also enforced
here: one JSON file per approval under ``var/egress/``, updated under an exclusive file lock. A call is
counted before it is sent and never refunded. Cost uses a conservative per-token upper bound, so the
estimate can only overstate real spend."""

from __future__ import annotations

import fcntl
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from omniocr.config import Approval

# CNY per million tokens. Deliberately above the published list price so the estimate is an upper bound.
PRICE_UPPER_BOUND_CNY_PER_MTOK = {"input": 4.0, "output": 16.0}


class BudgetExhausted(PermissionError):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class UsageState:
    calls: int
    cost_cny_upper_bound: float
    by_provider: dict[str, int]


class ApprovalUsage:
    def __init__(self, var_dir: Path) -> None:
        self.dir = var_dir / "egress"

    def _path(self, approval_id: str) -> Path:
        return self.dir / f"usage-{approval_id}.json"

    def _update(self, approval_id: str, fn: Any) -> UsageState:
        self.dir.mkdir(parents=True, exist_ok=True)
        path = self._path(approval_id)
        with path.open("a+", encoding="utf-8") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            fh.seek(0)
            raw = fh.read()
            data: dict[str, Any] = json.loads(raw) if raw.strip() else {}
            data.setdefault("calls", 0)
            data.setdefault("cost_cny_upper_bound", 0.0)
            data.setdefault("by_provider", {})
            fn(data)
            fh.seek(0)
            fh.truncate()
            fh.write(json.dumps(data, sort_keys=True))
            fh.flush()
        return UsageState(int(data["calls"]), float(data["cost_cny_upper_bound"]), dict(data["by_provider"]))

    def consume_call(self, approval: Approval, provider_id: str) -> UsageState:
        max_calls = int(approval.budget.get("max_calls", 0))
        max_cost = approval.budget.get("max_cost_cny")

        def take(d: dict[str, Any]) -> None:
            if d["calls"] >= max_calls:
                raise BudgetExhausted("call_limit_reached")
            if max_cost is not None and d["cost_cny_upper_bound"] >= float(max_cost):
                raise BudgetExhausted("cost_limit_reached")
            d["calls"] += 1
            d["by_provider"][provider_id] = d["by_provider"].get(provider_id, 0) + 1

        return self._update(approval.id, take)

    def record_tokens(self, approval_id: str, prompt_tokens: int, completion_tokens: int) -> UsageState:
        cost = (
            prompt_tokens * PRICE_UPPER_BOUND_CNY_PER_MTOK["input"]
            + completion_tokens * PRICE_UPPER_BOUND_CNY_PER_MTOK["output"]
        ) / 1_000_000

        def add(d: dict[str, Any]) -> None:
            d["cost_cny_upper_bound"] = round(d["cost_cny_upper_bound"] + cost, 6)
            d["prompt_tokens"] = d.get("prompt_tokens", 0) + prompt_tokens
            d["completion_tokens"] = d.get("completion_tokens", 0) + completion_tokens

        return self._update(approval_id, add)

    def state(self, approval_id: str) -> UsageState:
        return self._update(approval_id, lambda d: None)
