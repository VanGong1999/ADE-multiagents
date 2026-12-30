"""FR-33.4 standalone OCR response contract and FR-33.5 ledger, quota and fallback (offline fixtures only).

Every response here is synthetic; the real contract is UNVERIFIED and no request leaves the process.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml
from sqlalchemy import select

from omniocr.config import load_profile
from omniocr.data_factory.synth import generate
from omniocr.domain.states import NodeStatus
from omniocr.egress.gateway import EgressGateway
from omniocr.egress.policy import EgressPolicy
from omniocr.egress.providers import ProviderEntry, ProviderRegistry
from omniocr.egress.samples import ApprovedSample, SampleRegistry
from omniocr.egress.transport import TransportError, TransportResponse, TransportTimeout
from omniocr.engines.base import PageInput
from omniocr.engines.deepseek.ocr import (
    CONTRACT,
    DeepSeekOcrAdapter,
    OcrRequestRejected,
    PageManifest,
    build_ocr_multipart,
    parse_ocr_response,
)
from omniocr.pipeline.invocations import InvocationLedger
from omniocr.pipeline.kill_switch import KillSwitches
from omniocr.pipeline.queue import Lease
from omniocr.storage.models import Document, Job, PageRow, WorkItem
from omniocr.storage.repo import Repo

pytestmark = pytest.mark.security

FAKE_KEY = "sk-unit-test-fake-key-111111111111"
M = [PageManifest(0, 2000, 1000, "a" * 64)]


def _body(pages, count=None, **extra) -> bytes:  # type: ignore[no-untyped-def]
    return json.dumps(
        {"page_count": len(pages) if count is None else count, "pages": pages, **extra}
    ).encode()


def _page(i=0, text="合同编号 HT-1", finish="stop", blocks=None):  # type: ignore[no-untyped-def]
    p = {"index": i, "text": text, "finish_reason": finish}
    if blocks is not None:
        p["blocks"] = blocks
    return p


def test_contract_stays_unverified() -> None:
    assert CONTRACT == "UNVERIFIED"


def test_boxes_convert_with_the_page_manifest() -> None:
    body = _body(
        [
            _page(
                blocks=[
                    {"text": "合同编号", "bbox": [0, 0, 500, 100]},
                    {"text": "HT-1", "bbox": [500, 0, 1000, 100]},
                ]
            )
        ],
        usage={"prompt_tokens": 3, "completion_tokens": 9},
    )
    out = parse_ocr_response(200, b"\n\n" + body, M)
    assert out.outcome == "ok" and out.usage_observed == {"prompt_tokens": 3, "completion_tokens": 9}
    page = out.pages[0]
    assert page.localization == "box" and page.issues == []
    assert page.observations[1].polygon == [(1000.0, 0.0), (2000.0, 0.0), (2000.0, 100.0), (1000.0, 100.0)]


@pytest.mark.parametrize(
    "blocks,issue",
    [
        ([{"text": "合同编号 HT-1", "bbox": [0, 0, 1001, 10]}], "box_out_of_range"),
        ([{"text": "合同编号 HT-1", "bbox": [10, 10, 10, 20]}], "box_degenerate"),
        ([{"text": "合同编号 HT-1", "bbox": [0, 0, 10]}], "box_shape"),
        ([{"text": "合同编号 HT-1", "bbox": [0, 0, True, 10]}], "box_shape"),
        ([{"text": "别的文字", "bbox": [0, 0, 10, 10]}], "box_text_misaligned"),
        ([], "blocks_malformed"),
    ],
)
def test_invalid_boxes_degrade_to_page_level_and_keep_text(blocks, issue) -> None:  # type: ignore[no-untyped-def]
    out = parse_ocr_response(200, _body([_page(blocks=blocks)]), M)
    page = out.pages[0]
    assert out.outcome == "ok" and page.localization == "page" and issue in page.issues
    assert [(o.granularity, o.text, o.polygon) for o in page.observations] == [
        ("page", "合同编号 HT-1", None)
    ]


@pytest.mark.parametrize(
    "status,body,outcome",
    [
        (200, _body([_page(finish="length")]), "partial"),
        (200, json.dumps({"error": {"message": "quota"}}).encode(), "provider_error"),
        (200, b"\n\n\n", "malformed"),
        (200, b'{"page_count": 1, "page_count": 1, "pages": []}', "malformed"),
        (200, _body([_page()], count=2), "page_mismatch"),
        (200, _body([_page(0), _page(0)]), "page_mismatch"),
        (200, _body([_page(1)]), "page_mismatch"),
        (200, _body([_page(-1)]), "page_mismatch"),
        (200, _body([_page(finish="content_filter")]), "malformed"),
        (200, _body([{"index": 0, "text": None, "finish_reason": "stop"}]), "malformed"),
        (500, b"oops", "http_error"),
    ],
)
def test_response_classification(status, body, outcome) -> None:  # type: ignore[no-untyped-def]
    assert parse_ocr_response(status, body, M).outcome == outcome


def test_extra_pages_and_size_limit() -> None:
    two = [PageManifest(0, 10, 10, "a" * 64), PageManifest(1, 10, 10, "b" * 64)]
    assert parse_ocr_response(200, _body([_page(0)]), two).outcome == "page_mismatch"
    out = parse_ocr_response(200, _body([_page(1), _page(0)]), two)
    assert (
        out.outcome == "ok"
        and [p.index for p in out.pages] == [0, 1]
        and "pages_reordered" in out.pages[0].issues
    )
    assert parse_ocr_response(200, b" " * 20, M, max_bytes=10).outcome == "too_large"


def test_multipart_accepts_only_one_png_or_jpeg() -> None:
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 10
    body, ctype = build_ocr_multipart([png], {})
    boundary = ctype.split("boundary=")[1]
    assert body.count(f"--{boundary}".encode()) == 3 and b'name="purpose"\r\n\r\nocr' in body
    assert b"Content-Type: image/png" in body and png in body
    for bad in ([b"%PDF-1.7"], [png, png], []):
        with pytest.raises(OcrRequestRejected):
            build_ocr_multipart(bad, {})
    with pytest.raises(OcrRequestRejected):
        build_ocr_multipart([png], {"purpose": "chat"})


class FakeTransport:
    def __init__(self, *responses) -> None:  # type: ignore[no-untyped-def]
        self.responses = list(responses)
        self.calls: list[tuple[str, dict[str, str], bytes]] = []

    def send(self, url: str, headers: dict[str, str], body: bytes, timeout_s: float) -> TransportResponse:
        self.calls.append((url, dict(headers), body))
        r = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        if isinstance(r, Exception):
            raise r
        return r


@pytest.fixture
def ocr(app, tmp_path: Path, monkeypatch):  # type: ignore[no-untyped-def]
    root = tmp_path / "root"
    (root / "configs" / "approvals").mkdir(parents=True)
    now = datetime.now(UTC)
    (root / "configs" / "approvals" / "A4.yaml").write_text(
        yaml.safe_dump(
            {
                "id": "A4",
                "scope": "deepseek_sample_verify",
                "window": {"start": now - timedelta(hours=1), "end": now + timedelta(hours=1)},
                "budget": {"max_calls": 4},
                "kill_switch": "configs/approvals/A4.disabled",
            }
        ),
        encoding="utf-8",
    )
    sample = generate(601)
    res = app.submit(sample, "ds-ocr")
    app.ctx.runner().run_until_idle(max_steps=400)
    provider = ProviderEntry(
        provider_id="DS-OCR",
        transport_type="deepseek_ocr",
        credential_ref="env:DEEPSEEK_API_KEY",
        allowed_origin="https://api.deepseek.com",
        allowed_path_ids={"ocr": "/v1/tools/ocr"},
        tenant_grants=[app.a.scope.tenant_id],
        workspace_grants=[app.a.scope.workspace_id],
        effective_model_identity="fixture-ocr",
        contract_verified_at=now,
        approval_id="A4",
        kill_switch="configs/approvals/A4.disabled",
        allowed_prompt_ids=["ocr_page_v1"],
        enabled=True,
        rate_profile={"max_calls_per_window": 10},
    )
    samples = SampleRegistry(
        approval_id="A4",
        samples=[
            ApprovedSample(
                sha256=sample.sha256, source_class="synthetic", license="synthetic", manifest_id="m"
            )
        ],
    )
    profile = load_profile("mock").model_copy(update={"egress": {"deepseek": "approved_public_sample"}})
    policy = EgressPolicy(profile, ProviderRegistry(providers=[provider]), samples, app.ctx.store, root=root)
    monkeypatch.setenv("DEEPSEEK_API_KEY", FAKE_KEY)
    with app.ctx.db.tenant_session(app.a.scope) as s:
        page = s.execute(
            select(PageRow).where(PageRow.job_id == res.job_id, PageRow.page_index == 0)
        ).scalar_one()
        item = s.execute(
            select(WorkItem).where(WorkItem.job_id == res.job_id, WorkItem.node_id == "recognize")
        ).scalar_one()
        doc = s.execute(select(Document).where(Document.id == res.document_id)).scalar_one()
        _, png = app.ctx.store.read(Repo(s, app.a.scope), page.render_artifact_id, include_hidden=True)
        art, w, h, item_id = page.render_artifact_id, page.width_px, page.height_px, item.id
        src_sha = doc.sha256
    img = tmp_path / "p0.png"
    img.write_bytes(png)
    return {
        "policy": policy,
        "res": res,
        "art": art,
        "manifest": PageManifest(0, w, h, hashlib.sha256(png).hexdigest()),
        "page": PageInput(img, w, h, 200, 0, src_sha, "chi_sim+eng"),
        "item": item_id,
        "sample": sample,
    }


def _lease(app, ocr, attempt=1) -> Lease:  # type: ignore[no-untyped-def]
    """Grant the attempt the way the queue does: the item is running under this lease epoch."""
    with app.ctx.db.tenant_session(app.a.scope) as s:
        item = s.execute(select(WorkItem).where(WorkItem.id == ocr["item"])).scalar_one()
        s.execute(select(Job).where(Job.id == item.job_id)).scalar_one().status = "running"
        item.lease_expires_at = datetime.now(UTC) + timedelta(minutes=5)
        item.status, item.lease_epoch, item.attempt = NodeStatus.RUNNING.value, attempt, attempt
        payload = dict(item.payload)
    return Lease(
        ocr["item"], ocr["res"].job_id, "recognize", "recognize", attempt, attempt, app.a.scope, payload
    )


def _adapter(app, ocr, transport) -> DeepSeekOcrAdapter:  # type: ignore[no-untyped-def]
    gw = EgressGateway(app.ctx.db, ocr["policy"], transport)
    return DeepSeekOcrAdapter(app.ctx, gw, app.ctx.providers["FIXTURE"])


def _ok_body(ocr) -> bytes:  # type: ignore[no-untyped-def]
    lines = ocr["sample"].ground_truth["pages"][0]["lines"]
    return _body([_page(text="\n".join(line["text"] for line in lines))], usage={"completion_tokens": 40})


def _states(app, ocr) -> list[tuple[int, str, str | None, int]]:  # type: ignore[no-untyped-def]
    rows = InvocationLedger(app.ctx.db).rows(app.a.scope, ocr["res"].job_id)
    return [(r.attempt, r.state, r.reason, r.billable_units) for r in rows if r.provider == "DS-OCR"]


def test_success_goes_through_gateway_and_ledger(app, ocr) -> None:  # type: ignore[no-untyped-def]
    t = FakeTransport(TransportResponse(200, b"\n" + _ok_body(ocr)))
    out = _adapter(app, ocr, t).recognize(_lease(app, ocr), ocr["art"], ocr["manifest"], ocr["page"])
    assert out.source == "deepseek_ocr" and out.outcome == "ok" and out.result is not None
    assert out.result.engine_id == "DS-OCR" and out.result.lineage == "deepseek"
    assert out.usage_observed == {"completion_tokens": 40}
    assert out.pages[0].localization == "page"  # plain text mode carries no boxes
    url, headers, body = t.calls[0]
    assert url == "https://api.deepseek.com/v1/tools/ocr" and headers["Content-Type"].startswith("multipart/")
    assert body.count(b"\x89PNG") == 1
    assert _states(app, ocr) == [(1, "succeeded", None, 1)]
    again = _adapter(app, ocr, FakeTransport(TransportResponse(500, b""))).recognize(
        _lease(app, ocr, 2), ocr["art"], ocr["manifest"], ocr["page"]
    )
    assert again.source == "deepseek_ocr" and len(t.calls) == 1  # reused, not resent
    assert [s[1] for s in _states(app, ocr)] == ["succeeded", "reused"]


@pytest.mark.parametrize(
    "response,outcome,state",
    [
        (TransportTimeout("t"), "unknown_delivery", "unknown_delivery"),
        (TransportError("ConnectionResetError"), "unknown_delivery", "unknown_delivery"),
        (TransportResponse(502, b""), "unknown_delivery", "unknown_delivery"),
        (TransportResponse(429, b""), "http_error", "failed"),
        (TransportResponse(400, b""), "http_error", "failed"),
        (TransportResponse(200, json.dumps({"error": {"code": 1}}).encode()), "provider_error", "failed"),
        (TransportResponse(200, b"\n\n"), "malformed", "failed"),
    ],
)
def test_failures_fall_back_to_the_local_engine(app, ocr, response, outcome, state) -> None:  # type: ignore[no-untyped-def]
    out = _adapter(app, ocr, FakeTransport(response)).recognize(
        _lease(app, ocr), ocr["art"], ocr["manifest"], ocr["page"]
    )
    assert out.source == "fallback" and out.outcome == outcome
    assert out.result is not None and out.result.engine_id == "FIXTURE" and out.result.observations
    assert _states(app, ocr)[0][1] == state


def test_unknown_delivery_is_never_resent(app, ocr) -> None:  # type: ignore[no-untyped-def]
    t = FakeTransport(TransportTimeout("t"))
    _adapter(app, ocr, t).recognize(_lease(app, ocr), ocr["art"], ocr["manifest"], ocr["page"])
    t.responses = [TransportResponse(200, _ok_body(ocr))]
    out = _adapter(app, ocr, t).recognize(_lease(app, ocr, 2), ocr["art"], ocr["manifest"], ocr["page"])
    assert len(t.calls) == 1 and out.source == "fallback" and out.reason == "UNKNOWN_DELIVERY_PENDING"
    assert [s[1] for s in _states(app, ocr)] == ["unknown_delivery", "blocked"]
    assert _states(app, ocr)[0][3] == 1  # conservatively charged


def test_contract_failure_is_not_resent_on_retry(app, ocr) -> None:  # type: ignore[no-untyped-def]
    t = FakeTransport(TransportResponse(422, b""))
    _adapter(app, ocr, t).recognize(_lease(app, ocr), ocr["art"], ocr["manifest"], ocr["page"])
    out = _adapter(app, ocr, t).recognize(_lease(app, ocr, 2), ocr["art"], ocr["manifest"], ocr["page"])
    assert len(t.calls) == 1 and out.reason == "CONTRACT_FAILED_NOT_RESENT"


@pytest.mark.parametrize("status", [401, 402])
def test_credential_or_balance_errors_disable_the_route(app, ocr, status) -> None:  # type: ignore[no-untyped-def]
    t = FakeTransport(TransportResponse(status, b""))
    out = _adapter(app, ocr, t).recognize(_lease(app, ocr), ocr["art"], ocr["manifest"], ocr["page"])
    assert out.outcome == "route_disabled" and out.source == "fallback"
    assert KillSwitches(app.ctx.db).engaged("egress", "DS-OCR", app.a.scope.tenant_id) is not None
    out2 = _adapter(app, ocr, t).recognize(_lease(app, ocr, 2), ocr["art"], ocr["manifest"], ocr["page"])
    assert len(t.calls) == 1 and out2.reason == "EGRESS_DENIED:kill_switch_engaged"


def test_quota_exhaustion_falls_back_without_sending(app, ocr) -> None:  # type: ignore[no-untyped-def]
    t = FakeTransport(TransportResponse(400, b""))
    for attempt in range(1, 7):
        lease = _lease(app, ocr, attempt)
        manifest = PageManifest(0, ocr["manifest"].width_px, ocr["manifest"].height_px, f"{attempt:064d}")
        _adapter(app, ocr, t).recognize(lease, ocr["art"], manifest, ocr["page"])
    assert len(t.calls) == 4  # approval budget max_calls=4
    assert sum(1 for s in _states(app, ocr) if s[2] == "EGRESS_DENIED:call_limit_reached") == 2


def test_private_input_is_denied_before_any_send(app, ocr, synth) -> None:  # type: ignore[no-untyped-def]
    other = app.submit(synth, "private")
    with app.ctx.db.tenant_session(app.a.scope) as s:
        src = s.execute(
            select(Document.source_artifact_id).where(Document.id == other.document_id)
        ).scalar_one()
    t = FakeTransport(TransportResponse(200, _ok_body(ocr)))
    out = _adapter(app, ocr, t).recognize(_lease(app, ocr), src, ocr["manifest"], ocr["page"])
    assert t.calls == [] and out.source == "fallback" and out.reason.startswith("EGRESS_DENIED:")


def test_no_secret_in_ledger_or_audit(app, ocr) -> None:  # type: ignore[no-untyped-def]
    from omniocr.storage.models import AuditEvent, Invocation

    t = FakeTransport(TransportResponse(200, _ok_body(ocr)))
    _adapter(app, ocr, t).recognize(_lease(app, ocr), ocr["art"], ocr["manifest"], ocr["page"])
    with app.ctx.db.tenant_session(app.a.scope) as s:
        dump = json.dumps(
            [a.data for a in s.execute(select(AuditEvent)).scalars()]
            + [[i.reason, i.materialized, i.wire_digest] for i in s.execute(select(Invocation)).scalars()],
            default=str,
        )
    assert FAKE_KEY not in dump


@pytest.mark.parametrize("how", ["superseded", "cancelled"])
def test_fenced_attempt_never_sends(app, ocr, how) -> None:  # type: ignore[no-untyped-def]
    lease = _lease(app, ocr)
    with app.ctx.db.tenant_session(app.a.scope) as s:
        item = s.execute(select(WorkItem).where(WorkItem.id == ocr["item"])).scalar_one()
        if how == "superseded":
            item.lease_epoch += 1
        else:
            item.status = NodeStatus.CANCELLED.value
    t = FakeTransport(TransportResponse(200, _ok_body(ocr)))
    out = _adapter(app, ocr, t).recognize(lease, ocr["art"], ocr["manifest"], ocr["page"])
    assert (out.source, out.reason, out.result) == ("cancelled", "CANCELLED_BEFORE_SEND", None)
    assert t.calls == []
    assert _states(app, ocr) == [(1, "failed", "CANCELLED_BEFORE_SEND", 0)]


def test_duplicate_same_attempt_does_not_resend(app, ocr):
    transport = FakeTransport(TransportResponse(200, _ok_body(ocr)))
    adapter = _adapter(app, ocr, transport)
    lease = _lease(app, ocr)
    for _ in range(2):
        result = adapter.recognize(lease, ocr["art"], ocr["manifest"], ocr["page"])
        assert result.outcome == "ok"
    assert len(transport.calls) == 1
    assert _states(app, ocr) == [(1, "succeeded", None, 1)]


def test_deadline_fences_even_a_previously_successful_recording(app, ocr):
    """A paid result can be retained without authorizing a new, expired reader."""
    transport = FakeTransport(TransportResponse(200, _ok_body(ocr)))
    adapter = _adapter(app, ocr, transport)
    first = adapter.recognize(_lease(app, ocr), ocr["art"], ocr["manifest"], ocr["page"])
    assert first.outcome == "ok"
    retry = _lease(app, ocr, 2)
    with app.ctx.db.tenant_session(app.a.scope) as s:
        s.get(Job, retry.job_id).deadline_at = datetime.now(UTC) - timedelta(seconds=1)
    expired = adapter.recognize(retry, ocr["art"], ocr["manifest"], ocr["page"])
    assert (expired.source, expired.result, expired.reason) == ("cancelled", None, "CANCELLED_BEFORE_SEND")
    assert len(transport.calls) == 1
    assert _states(app, ocr) == [(1, "succeeded", None, 1), (2, "failed", "CANCELLED_BEFORE_SEND", 0)]
