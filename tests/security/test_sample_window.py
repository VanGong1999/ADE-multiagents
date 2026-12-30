"""Short live windows use stricter limits than the outer approval. No network here."""

import json
from datetime import UTC, datetime, timedelta

import pytest
from tools import deepseek_extract_eval as sample

from omniocr.config import Approval
from omniocr.egress.transport import TransportError, TransportResponse
from omniocr.egress.usage import ApprovalUsage


def test_window_checks_cumulative_ledger_and_disarms_before_transport(tmp_path, monkeypatch):
    now = datetime.now(UTC)
    approval = Approval(
        id="A4",
        scope="deepseek_sample_verify",
        window={"start": now, "end": now + timedelta(hours=5)},
        budget={"max_calls": 100, "max_cost_cny": 5},
    )
    monkeypatch.setattr(sample, "active_approval", lambda *a, **kw: approval)
    ledger = ApprovalUsage(tmp_path)
    seen = []

    def send(*args):
        seen.append(True)
        return TransportResponse(200, b"{}")

    monkeypatch.setattr(sample.UrllibTransport, "send", send)
    window = sample.SampleWindow(now, 0, ledger)
    assert not window.valid(now - timedelta(seconds=1)) and not window.valid(now + timedelta(hours=2))
    url = "https://api.deepseek.com/chat/completions"
    wire = json.dumps({"model": "deepseek-flash", "max_tokens": 2048}).encode()
    window.armed = True
    with pytest.raises(TransportError):
        window.send(url, {}, wire, 60)
    ledger.consume_call(approval, "DS-CHAT")
    for invalid in (wire.replace(b"flash", b"other"), wire.replace(b"2048", b"2049"), wire + b" " * 32768):
        with pytest.raises(TransportError):
            window.send(url, {}, invalid, 60)
    with pytest.raises(TransportError):
        window.send(url + "/other", {}, wire, 60)
    assert not seen
    for i in range(3):
        if i:
            ledger.consume_call(approval, "DS-CHAT")
        window.armed = True
        assert window.send(url, {}, wire, 60).status == 200
        assert not window.armed
    window.armed = True
    ledger.consume_call(approval, "DS-CHAT")
    with pytest.raises(TransportError):
        window.send(url, {}, wire, 60)
    assert len(seen) == 3
