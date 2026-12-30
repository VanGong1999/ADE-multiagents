"""No socket is ever opened, including when an approval is simulated."""

import hashlib
import os
from datetime import UTC, datetime, timedelta

import pytest
from tests.integration.test_mineru import pin, response

from omniocr.config import Approval
from omniocr.engines.base import EngineError
from omniocr.engines.local_mineru import CONTRACT, ScopedMinerU, approved_mineru


@pytest.fixture()
def simulated(tmp_path, monkeypatch):
    page = pin(tmp_path)
    now = datetime.now(UTC)
    monkeypatch.setattr("omniocr.engines.mineru_output._listener_owners", lambda _: [os.geteuid()])
    permit = Approval(
        mineru_direct_writer_uid=os.geteuid(),
        id="A1",
        scope="existing_local_ocr_synthetic_only",
        engines=["E01"],
        window={"start": now - timedelta(minutes=1), "end": now + timedelta(minutes=5)},
        budget={
            "max_calls": 2,
            "max_inferences_per_service": 2,
            "max_concurrency": 1,
            "max_cost_cny": 0,
            "timeout_s": 5,
        },
        contract=CONTRACT,
        endpoint_sha256=hashlib.sha256(b"http://127.0.0.1:18765/file_parse").hexdigest(),
        dataset_lineage="synthetic:test",
        operations=["infer_single_synthetic_page"],
        synthetic_pairs={page.source_sha256: hashlib.sha256(page.image_path.read_bytes()).hexdigest()},
        kill_switch="configs/approvals/A1.test.disabled",
    )
    stop = tmp_path / permit.kill_switch
    stop.parent.mkdir(parents=True)
    for name in ["local_mineru", "mineru"]:
        monkeypatch.setattr(
            f"omniocr.engines.{name}.active_approval", lambda _: None if stop.exists() else permit
        )
    monkeypatch.setattr("omniocr.engines.local_mineru.REPO_ROOT", tmp_path)
    monkeypatch.setenv("OMNIOCR_MINERU_PORT", "18765")
    calls = []

    async def fake_post(self, body, timeout, folder):
        assert body.startswith(b"%PDF") and timeout == 5
        calls.append(folder)
        return response()

    monkeypatch.setattr(ScopedMinerU, "_post", fake_post)
    return page, permit, stop, calls


def test_persistent_cap_and_endpoint_pinning(simulated, tmp_path):
    page, permit, stop, calls = simulated
    with pytest.raises(EngineError):
        ScopedMinerU(permit, 18766, tmp_path)
    for _ in range(2):
        approved_mineru().recognize(page, 40)
    assert stop.exists() and len(calls) == 2
    stop.unlink()
    with pytest.raises(EngineError):
        approved_mineru()
    assert len(calls) == 2


@pytest.mark.parametrize("failure", ["drift", "abandoned", "kill", "tampered"])
def test_fault_disables_inference(simulated, monkeypatch, failure):
    page, _permit, stop, calls = simulated
    provider = approved_mineru()

    async def drift(self, body, timeout, folder):
        calls.append(folder)
        return b"{}"

    if failure == "drift":
        monkeypatch.setattr(ScopedMinerU, "_post", drift)
    elif failure == "abandoned":
        provider.meter.write_bytes(b"1")
    elif failure == "kill":
        stop.touch()
    else:
        page.image_path.write_bytes(b"bad")
    with pytest.raises(EngineError):
        provider.recognize(page, 40)
    assert stop.exists() == (failure != "tampered")
    assert len(calls) == int(failure == "drift")


@pytest.mark.parametrize("owners", [[], [0], [999999], [os.geteuid(), os.geteuid()]])
def test_mineru_revalidates_writer_before_reservation(simulated, owners, monkeypatch):
    page, _, _, calls = simulated
    provider = approved_mineru()
    monkeypatch.setattr("omniocr.engines.mineru_output._listener_owners", lambda _: owners)
    with pytest.raises(EngineError, match="MINERU_OUTPUT_OWNERSHIP_UNVERIFIED"):
        provider.recognize(page, 5)
    assert not provider.meter.exists() and not calls


def test_mineru_blocks_drift_after_reservation(simulated, monkeypatch):
    page, _, stop, calls = simulated
    provider = approved_mineru()
    owners = iter([[os.geteuid()], [0]])
    monkeypatch.setattr("omniocr.engines.mineru_output._listener_owners", lambda _: next(owners))
    with pytest.raises(EngineError, match="MINERU_OUTPUT_OWNERSHIP_UNVERIFIED"):
        provider.recognize(page, 5)
    assert not calls and stop.exists()
    assert not any(p.is_dir() for p in provider.private.iterdir())
