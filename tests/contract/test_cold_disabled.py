"""FR-01.4: cold-weight engines have a configuration contract only; every runtime call is DISABLED."""

from __future__ import annotations

import pytest

from omniocr.config import REPO_ROOT
from omniocr.engines.base import EngineError, EngineErrorCode
from omniocr.engines.cold import ColdEngineConfig, ColdEngineManager, ColdState
from omniocr.engines.registry import load_registry


@pytest.mark.parametrize("op", ["start", "stop", "drain", "reclaim_idle"])
def test_every_runtime_operation_is_disabled(op: str) -> None:
    m = ColdEngineManager(ColdEngineConfig(engine_id="E06", admin_approval_ref="appr-1"))
    with pytest.raises(EngineError) as e:
        getattr(m, op)()
    assert e.value.code is EngineErrorCode.DISABLED
    assert m.state is ColdState.DISABLED


def test_states_cover_the_lifecycle_contract() -> None:
    assert {s.value for s in ColdState} == {"disabled", "stopped", "starting", "ready", "draining", "failed"}


def test_shared_gpu_preemption_cannot_be_configured() -> None:
    with pytest.raises(ValueError):
        ColdEngineConfig(engine_id="E07", allow_shared_gpu_preemption=True)


def test_registry_keeps_cold_weights_disabled_and_undispatchable() -> None:
    reg = load_registry(REPO_ROOT / "configs" / "engines" / "registry.example.yaml")
    for eid in ("E06", "E07", "E08"):
        e = reg.get(eid)
        assert e.status.value == "disabled" and not e.dispatchable
