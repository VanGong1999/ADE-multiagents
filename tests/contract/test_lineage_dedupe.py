"""FR-01.3: config snapshots, inflight limits and lineage deduplication."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from omniocr.engines.config import (
    ConfigStore,
    EngineConfig,
    EngineConfigSet,
    InflightLimiter,
    QueueFull,
    Vote,
    independent_groups,
    independent_support,
)


def _set() -> EngineConfigSet:
    return EngineConfigSet(
        version=1,
        engines=(
            EngineConfig(engine_id="E02", lineage="glm-ocr", endpoint_allowlist=("glm.direct",)),
            EngineConfig(engine_id="E05", via="E02"),  # aggregator forwarding GLM
            EngineConfig(engine_id="E04", lineage="pp-ocrv5"),
            EngineConfig(engine_id="E09", lineage="tesseract", queue_cap=1),
        ),
    )


def test_direct_and_forwarded_glm_are_one_vote() -> None:
    cfg = _set()
    votes = [
        Vote("E02", cfg.lineage_of("E02"), "金额 100.00"),
        Vote("E05", cfg.lineage_of("E05"), "金额 100.00"),
        Vote("E04", cfg.lineage_of("E04"), "金额 100.00"),
    ]
    assert cfg.lineage_of("E05") == "glm-ocr"
    assert independent_support(votes, "金额 100.00") == 2
    assert [len(g) for g in independent_groups(votes)] == [2, 1]


def test_reported_lineage_wins_and_unknown_lineage_is_never_independent() -> None:
    cfg = _set()
    assert cfg.lineage_of("E05", reported="paddle-vl") == "paddle-vl"
    votes = [Vote("E05", None, "x"), Vote("E99", cfg.lineage_of("E99"), "x")]
    assert independent_support(votes, "x") == 0
    assert all(g[0].lineage is None for g in independent_groups(votes))


def test_via_cycle_yields_unknown_lineage() -> None:
    cfg = EngineConfigSet(
        version=1, engines=(EngineConfig(engine_id="A", via="B"), EngineConfig(engine_id="B", via="A"))
    )
    assert cfg.lineage_of("A") is None


def test_hot_update_only_affects_new_jobs() -> None:
    store = ConfigStore(_set())
    pinned = store.pin()
    new = store.update([EngineConfig(engine_id="E09", lineage="tesseract", max_inflight=2)])
    assert pinned.version == 1 and pinned.get("E02").lineage == "glm-ocr"
    assert store.pin().version == 2 and store.pin() is new
    with pytest.raises(KeyError):
        new.get("E02")
    assert store.get(1).digest == pinned.digest != new.digest


@pytest.mark.parametrize(
    "kw",
    [
        {"endpoint_allowlist": ("http://10.0.0.1:19080",)},
        {"endpoint_allowlist": ("localhost:19081",)},
        {"auth_secret_env": "sk-live-abc"},
        {"max_inflight": 0},
        {"unknown_field": 1},
    ],
)
def test_config_rejects_addresses_secrets_and_unknown_fields(kw: dict) -> None:
    with pytest.raises(ValidationError):
        EngineConfig(engine_id="E01", **kw)


def test_inflight_caps_default_one_per_engine_two_global_and_bounded_queue() -> None:
    lim = InflightLimiter(_set())
    assert lim.try_acquire("E02")
    assert not lim.try_acquire("E02")  # per-engine 1
    assert lim.try_acquire("E04")
    assert not lim.try_acquire("E09")  # global 2
    with pytest.raises(QueueFull):
        lim.try_acquire("E09")  # queue_cap 1 already used
    lim.leave_queue("E09")
    lim.release("E02")
    assert lim.try_acquire("E09")
    assert lim.inflight() == 2
    with pytest.raises(RuntimeError):
        lim.release("E05")
