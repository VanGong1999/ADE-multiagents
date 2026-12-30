"""Local OCR and normal agent/gateway path with an isolated ledger and fake HTTP response."""

import argparse
import json
from datetime import UTC, datetime, timedelta

import pytest
from tools import deepseek_extract_eval as sample

from omniocr.app_context import build_context
from omniocr.config import Approval
from omniocr.egress.policy import EgressPolicy
from omniocr.egress.transport import TransportResponse
from omniocr.egress.usage import ApprovalUsage

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("status", [200, 500])
def test_cpu_text_only_sample_and_stop_on_provider_error(tmp_path, monkeypatch, status):
    now = datetime.now(UTC)
    approval = Approval(
        id="A4",
        scope="deepseek_sample_verify",
        window={"start": now, "end": now + timedelta(hours=3)},
        budget={"max_calls": 3, "max_cost_cny": 1},
    )
    for module in [
        "omniocr.agent_runtime.broker",
        "omniocr.egress.gateway",
        "omniocr.egress.policy",
        "tools.deepseek_extract_eval",
    ]:
        monkeypatch.setattr(module + ".active_approval", lambda *args, **kw: approval)
    monkeypatch.setattr(sample, "EgressPolicy", lambda *a: EgressPolicy(*a, root=tmp_path))
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-only-placeholder")
    # The distributed template is intentionally unverified. Only the fake transport
    # in this test has a known model and a verified response contract.
    registry = sample.load_providers(sample.REPO / "configs/egress/providers.example.yaml")
    chat = registry.get("DS-CHAT")
    assert chat is not None
    registry.providers[registry.providers.index(chat)] = chat.model_copy(
        update={"effective_model_identity": "deepseek-flash", "contract_verified_at": now}
    )
    monkeypatch.setattr(sample, "load_providers", lambda _: registry)
    attempts = []

    def fake(self, url, headers, body, timeout_s):
        wire = json.loads(body)
        assert wire["model"] == "deepseek-flash"
        assert "合同" in wire["messages"][1]["content"]
        assert all(isinstance(m["content"], str) for m in wire["messages"])
        attempts.append(True)
        return TransportResponse(
            status,
            json.dumps(
                {
                    "model": "deepseek-flash",
                    "usage": {"prompt_tokens": 100, "completion_tokens": 12},
                    "choices": [{"message": {"content": '{"fields":[]}'}, "finish_reason": "stop"}],
                }
            ).encode(),
        )

    monkeypatch.setattr(sample.UrllibTransport, "send", fake)
    window = sample.SampleWindow(now, 0, ApprovalUsage(tmp_path / "var"))
    ctx = build_context(tmp_path / "work", profile="cpu")
    args = argparse.Namespace(cpu=True, docs=2, seed=5022, max_tokens=2048, report=tmp_path / "sample.json")
    try:
        code = sample.evaluate(args, ctx, window, [["rules"], ["rules", "DS-CHAT"]], approval)
    finally:
        ctx.db.dispose()
    out = json.loads(args.report.read_text())
    assert len(attempts) == (2 if status == 200 else 1), out["modes"]
    assert code == int(status != 200)
    assert out["attempts"] == out["approval_usage_after"]["calls"] == len(attempts)
    assert out["stopped"] == (status != 200)
    assert "test-only-placeholder" not in args.report.read_text()
    combined = out["modes"]["rules+DS-CHAT"]
    assert combined["fields"]["expected"] == 12
    assert combined["documents"] == {
        "planned": 2,
        "attempted": len(attempts),
        "failed": int(status != 200),
        "not_started": 2 - len(attempts),
    }
    assert combined["fields"]["failed"] == combined["fields"]["not_started"] == (0 if status == 200 else 6)
    assert combined["fields"]["model_supported"] == 0
    assert combined["fields"]["model_supported_matches"] == 0
    if status == 500:
        assert combined["accuracy"] == 0
        assert all(v["failed"] == 1 and v["not_started"] == 1 for v in combined["per_field"].values())
    else:
        assert combined["fields"]["correct"] > 0
        assert combined["fields"]["rules_supported"] > 0
