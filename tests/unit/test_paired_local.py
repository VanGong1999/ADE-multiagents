"""Synthetic transport tests using in-memory responses only."""

import hashlib
import os
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
import yaml
from tests.integration.test_dual_ocr import reply
from tests.integration.test_mineru import pin, response

from omniocr.config import Approval
from omniocr.engines.base import EngineError
from omniocr.engines.paired_local import CONTRACTS, _Pair, approved_pair


@pytest.fixture()
def pair(tmp_path, monkeypatch):
    page = pin(tmp_path)
    now = datetime.now(UTC)
    endpoints = {
        "E01": "http://127.0.0.1:19101/file_parse",
        "E02": "http://127.0.0.1:19102/v1/chat/completions",
    }
    monkeypatch.setattr("omniocr.engines.mineru_output._listener_owners", lambda _: [os.geteuid()])
    permit = Approval(
        mineru_direct_writer_uid=os.geteuid(),
        id="A1",
        scope="existing_local_ocr_synthetic_only",
        engines=list(CONTRACTS),
        contracts=CONTRACTS,
        endpoint_sha256={k: hashlib.sha256(v.encode()).hexdigest() for k, v in endpoints.items()},
        window={"start": now - timedelta(minutes=1), "end": now + timedelta(minutes=10)},
        budget={
            "max_calls": 3,
            "max_inferences_per_service": 2,
            "max_concurrency": 1,
            "max_cost_cny": 0,
            "timeout_s": 4,
        },
        kill_switch="configs/approvals/A1.test.disabled",
        dataset_lineage="synthetic:test",
        synthetic_pairs={page.source_sha256: hashlib.sha256(page.image_path.read_bytes()).hexdigest()},
        operations=["infer_single_synthetic_page"],
    )
    stop = tmp_path / permit.kill_switch
    stop.parent.mkdir(parents=True)
    stop.with_name("A1.yaml").write_text(yaml.safe_dump(permit.model_dump(mode="json")))
    monkeypatch.setenv("OMNIOCR_MINERU_PORT", "19101")
    monkeypatch.setenv("OMNIOCR_GLM_PORT", "19102")
    calls = []

    async def post(self, eid, seconds, **kwargs):
        assert seconds == 4
        calls.append(eid)
        if eid == "E01":
            assert kwargs["files"]["files"][1].startswith(b"%PDF")
            return response()
        assert kwargs["json"]["model"] == "glm-ocr"
        return reply()

    monkeypatch.setattr(_Pair, "_post", post)
    return page, stop, calls


def test_pair_consumption_survives_reload(tmp_path, pair):
    page, stop, calls = pair
    miner, glm = approved_pair(tmp_path, room=lambda: True)
    miner.recognize(page, 8)
    miner, glm = approved_pair(tmp_path, room=lambda: True)
    miner.recognize(page, 8)
    with pytest.raises(EngineError):
        miner.recognize(page, 8)
    glm.recognize(page, 8)
    with pytest.raises(EngineError):
        glm.recognize(page, 8)
    assert calls == ["E01", "E01", "E02"] and not stop.exists()


@pytest.mark.parametrize("failure", ["timeout", "malformed"])
def test_uncertain_dispatch_stops_both(tmp_path, pair, monkeypatch, failure):
    page, stop, calls = pair

    async def post(*args, **kwargs):
        if failure == "timeout":
            raise TimeoutError
        return b"{}"

    monkeypatch.setattr(_Pair, "_post", post)
    miner, glm = approved_pair(tmp_path, room=lambda: True)
    with pytest.raises(EngineError):
        glm.recognize(page, 8)
    assert stop.exists() and not miner.active()
    stop.unlink()
    with pytest.raises(EngineError):
        approved_pair(tmp_path, room=lambda: True)


def test_no_transmission_after_revocation_or_wrong_source(tmp_path, pair, monkeypatch):
    page, stop, calls = pair
    with pytest.raises(EngineError):
        approved_pair(tmp_path)
    _, glm = approved_pair(tmp_path, room=lambda: False)
    with pytest.raises(EngineError):
        glm.recognize(page, 8)
    miner, glm = approved_pair(tmp_path, room=lambda: True)
    with pytest.raises(EngineError):
        glm.recognize(replace(page, source_sha256="b" * 64), 8)
    monkeypatch.setenv("OMNIOCR_GLM_PORT", "19103")
    with pytest.raises(EngineError):
        approved_pair(tmp_path, room=lambda: True)
    page.image_path.write_bytes(b"bad")
    with pytest.raises(EngineError):
        miner.recognize(page, 8)
    stop.touch()
    assert not miner.active() and not glm.active() and not calls


def test_pair_rejects_root_writer_without_request_or_gpu_check(tmp_path, pair, monkeypatch):
    page, _, calls = pair
    miner, _ = approved_pair(tmp_path, room=lambda: pytest.fail("unexpected device access"))
    monkeypatch.setattr("omniocr.engines.mineru_output._listener_owners", lambda _: [0])
    with pytest.raises(EngineError, match="MINERU_OUTPUT_OWNERSHIP_UNVERIFIED"):
        miner.recognize(page, 4)
    assert not calls and not list((tmp_path / "var/local-inference").glob("*.usage"))
