from __future__ import annotations

import os
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from omniocr.config import Approval
from omniocr.egress.secrets import load_env_file
from omniocr.egress.usage import ApprovalUsage, BudgetExhausted


def _appr(calls: int, cost: float | None = None) -> Approval:
    now = datetime.now(UTC)
    budget: dict[str, float] = {"max_calls": calls}
    if cost is not None:
        budget["max_cost_cny"] = cost
    return Approval(id="AX", scope="s", window={"start": now, "end": now + timedelta(hours=1)}, budget=budget)


def test_call_limit_is_shared_across_threads(tmp_path: Path) -> None:
    usage, appr = ApprovalUsage(tmp_path), _appr(25)
    won, lost = [], []

    def worker() -> None:
        for _ in range(10):
            try:
                usage.consume_call(appr, "P")
                won.append(1)
            except BudgetExhausted:
                lost.append(1)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(won) == 25 and len(lost) == 55
    assert usage.state("AX").calls == 25


def test_cost_upper_bound_stops_further_calls(tmp_path: Path) -> None:
    usage, appr = ApprovalUsage(tmp_path), _appr(100, cost=0.01)
    usage.consume_call(appr, "P")
    state = usage.record_tokens("AX", 1000, 1000)
    assert state.cost_cny_upper_bound == pytest.approx(0.02)
    with pytest.raises(BudgetExhausted) as exc:
        usage.consume_call(appr, "P")
    assert exc.value.reason == "cost_limit_reached"


def test_env_file_loads_only_named_variables_and_never_overrides(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    f = tmp_path / ".env"
    f.write_text("OMNI_T_A=one\nexport OMNI_T_B='two'\nOMNI_T_C=three\n", encoding="utf-8")
    monkeypatch.delenv("OMNI_T_A", raising=False)
    monkeypatch.setenv("OMNI_T_B", "kept")
    monkeypatch.delenv("OMNI_T_C", raising=False)
    loaded = load_env_file(f, frozenset({"OMNI_T_A", "OMNI_T_B"}))
    assert loaded == ["OMNI_T_A"]
    assert os.environ["OMNI_T_A"] == "one" and os.environ["OMNI_T_B"] == "kept"
    assert "OMNI_T_C" not in os.environ
