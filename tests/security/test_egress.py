from __future__ import annotations

import hashlib
import json
import pickle
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml
from sqlalchemy import select, update

from omniocr.config import REPO_ROOT, active_approval, load_profile
from omniocr.data_factory.synth import generate
from omniocr.egress.gateway import EgressDenied, EgressGateway, UnknownDelivery
from omniocr.egress.policy import EgressPolicy, EgressRequest
from omniocr.egress.providers import ProviderEntry, ProviderRegistry, RegistryError, load_providers
from omniocr.egress.samples import ApprovedSample, SampleRegistry, load_samples
from omniocr.egress.secrets import Secret, SecretRef, redact
from omniocr.egress.transport import TransportResponse, TransportTimeout
from omniocr.engines.deepseek.chat import build_chat_body, parse_chat_response
from omniocr.storage.models import Artifact, AuditEvent, Document

pytestmark = pytest.mark.security

FAKE_KEY = "sk-unit-test-fake-key-000000000000"
OK_BODY = json.dumps(
    {
        "choices": [
            {
                "message": {"content": '{"contract_no": "HT-1"}', "reasoning_content": "hidden"},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 10, "completion_tokens": 3},
    }
).encode()


@pytest.fixture
def app(app_any):
    return app_any


class RecordingTransport:
    def __init__(self, response: TransportResponse | Exception | None = None) -> None:
        self.calls: list[tuple[str, dict[str, str], bytes]] = []
        self.response = response or TransportResponse(200, OK_BODY)

    def send(self, url: str, headers: dict[str, str], body: bytes, timeout_s: float) -> TransportResponse:
        self.calls.append((url, dict(headers), body))
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


def _build(inputs: list[bytes], params: dict) -> tuple[bytes, str]:
    return build_chat_body("fixture-model", "field_extract_v1", f"{len(inputs)} inputs", ["contract_no"]), (
        "application/json"
    )


def _source_id(app, res, tenant=None) -> str:
    t = tenant or app.a
    with app.ctx.db.tenant_session(t.scope) as s:
        return s.execute(
            select(Document.source_artifact_id).where(Document.id == res.document_id)
        ).scalar_one()


def _audit(app, tenant=None) -> list[AuditEvent]:
    t = tenant or app.a
    with app.ctx.db.tenant_session(t.scope) as s:
        rows = s.execute(select(AuditEvent).where(AuditEvent.action.like("egress.%"))).scalars().all()
        s.expunge_all()
        return list(rows)


@pytest.fixture
def approved(app, tmp_path, monkeypatch):
    """A fully approved sample-verification setup inside a temporary root (never the repo's configs)."""
    root = tmp_path / "root"
    (root / "configs" / "approvals").mkdir(parents=True)
    now = datetime.now(UTC)
    (root / "configs" / "approvals" / "A4.yaml").write_text(
        yaml.safe_dump(
            {
                "id": "A4",
                "scope": "deepseek_sample_verify",
                "window": {"start": now - timedelta(hours=1), "end": now + timedelta(hours=1)},
                "budget": {"max_calls": 3},
                "kill_switch": "configs/approvals/A4.disabled",
            }
        ),
        encoding="utf-8",
    )
    sample = generate(501)
    res = app.submit(sample, "egress-sample")
    provider = ProviderEntry(
        provider_id="DS-CHAT",
        transport_type="deepseek_chat",
        credential_ref="env:DEEPSEEK_API_KEY",
        allowed_origin="https://api.deepseek.com",
        allowed_path_ids={"chat": "/chat/completions"},
        tenant_grants=[app.a.scope.tenant_id],
        workspace_grants=[app.a.scope.workspace_id],
        effective_model_identity="fixture-model",
        contract_verified_at=now,
        approval_id="A4",
        kill_switch="configs/approvals/A4.disabled",
        allowed_prompt_ids=["field_extract_v1"],
        enabled=True,
        rate_profile={"max_calls_per_window": 10},
    )
    samples = SampleRegistry(
        approval_id="A4",
        samples=[
            ApprovedSample(
                sha256=sample.sha256, source_class="synthetic", license="synthetic", manifest_id="m1"
            )
        ],
    )
    profile = load_profile("mock").model_copy(update={"egress": {"deepseek": "approved_public_sample"}})
    policy = EgressPolicy(profile, ProviderRegistry(providers=[provider]), samples, app.ctx.store, root=root)
    monkeypatch.setenv("DEEPSEEK_API_KEY", FAKE_KEY)
    return {"root": root, "policy": policy, "res": res, "sample": sample}


def _req(*ids: str) -> EgressRequest:
    return EgressRequest("DS-CHAT", "chat", "field_extract_v1", tuple(ids))


def test_repo_defaults_deny_before_any_io(app, synth) -> None:
    providers = load_providers(REPO_ROOT / "configs" / "egress" / "providers.example.yaml")
    for p in providers.providers:
        assert not p.enabled and p.tenant_grants == [] and p.workspace_grants == []
        assert (p.effective_model_identity is None) == (p.contract_verified_at is None)
    assert providers.get("DS-OCR").effective_model_identity is None  # endpoint observed as unsupported
    samples = load_samples(REPO_ROOT / "configs" / "egress" / "samples.example.yaml")
    policy = EgressPolicy(app.ctx.profile, providers, samples, app.ctx.store)
    transport = RecordingTransport()
    res = app.submit(synth, "x")
    with pytest.raises(EgressDenied) as exc:
        EgressGateway(app.ctx.db, policy, transport).call(app.a.scope, _req(_source_id(app, res)), _build)
    assert {
        "profile_egress_disabled",
        "provider_disabled",
        "tenant_not_granted",
        "workspace_not_granted",
        "lineage_root_not_approved_sample",
    } <= set(exc.value.reasons)
    assert ("approval_missing" in exc.value.reasons) == (active_approval("A4") is None)
    assert transport.calls == []
    [row] = _audit(app)
    assert row.action == "egress.denied" and row.target == "DS-CHAT"


def test_send_receipt_precedes_transport_and_matches_final_body(app, approved) -> None:
    observed: list[bytes] = []

    class TransportWithReceipt(RecordingTransport):
        def send(self, url, headers, body, timeout_s):
            assert observed == [body]  # durable caller receipt must exist before the transport starts
            return super().send(url, headers, body, timeout_s)

    transport = TransportWithReceipt()
    gateway = EgressGateway(app.ctx.db, approved["policy"], transport)
    gateway.call(app.a.scope, _req(_source_id(app, approved["res"])), _build, on_send=observed.append)
    assert len(transport.calls) == 1
    [audit] = _audit(app)
    assert audit.data["wire_digest"] == hashlib.sha256(transport.calls[0][2]).hexdigest()


def test_denied_egress_does_not_claim_a_send_receipt(app, approved) -> None:
    observed: list[bytes] = []
    (approved["root"] / "configs/approvals/A4.disabled").touch()
    gateway = EgressGateway(app.ctx.db, approved["policy"], RecordingTransport())
    with pytest.raises(EgressDenied):
        gateway.call(app.a.scope, _req(_source_id(app, approved["res"])), _build, on_send=observed.append)
    assert observed == []


def test_approved_synthetic_sample_and_its_derivative_are_sent(app, approved) -> None:
    src = _source_id(app, approved["res"])
    app.ctx.runner().run_until_idle()
    with app.ctx.db.tenant_session(app.a.scope) as s:
        render = s.execute(select(Artifact.id).where(Artifact.kind == "render")).scalars().first()
    transport = RecordingTransport()
    gw = EgressGateway(app.ctx.db, approved["policy"], transport)
    out = gw.call(app.a.scope, _req(src, render), _build)
    assert out.status == 200 and len(transport.calls) == 1
    url, headers, body = transport.calls[0]
    assert url == "https://api.deepseek.com/chat/completions"
    assert headers["Authorization"] == f"Bearer {FAKE_KEY}"
    sent = json.loads(body)
    assert sent["stream"] is False and "tools" not in sent
    rows = _audit(app)
    assert [r.action for r in rows] == ["egress.sent"]
    assert FAKE_KEY not in json.dumps([r.data for r in rows])
    outcome = parse_chat_response(out.status, out.body, ["contract_no"])
    assert outcome.outcome == "ok" and outcome.content == {"contract_no": "HT-1"}
    assert "hidden" not in repr(outcome)


def test_private_derivative_relabeled_public_is_denied(app, approved) -> None:
    private = app.submit(generate(777), "private")
    pid = _source_id(app, private)
    with app.ctx.db.tenant_session(app.a.scope) as s:
        s.execute(update(Artifact).where(Artifact.id == pid).values(data_class="approved_public"))
    transport = RecordingTransport()
    with pytest.raises(EgressDenied) as exc:
        EgressGateway(app.ctx.db, approved["policy"], transport).call(app.a.scope, _req(pid), _build)
    assert "lineage_root_not_approved_sample" in exc.value.reasons and transport.calls == []


def test_mixed_context_and_private_class_derivative_denied(app, approved) -> None:
    src = _source_id(app, approved["res"])
    private = _source_id(app, app.submit(generate(778), "private2"))
    transport = RecordingTransport()
    gw = EgressGateway(app.ctx.db, approved["policy"], transport)
    with pytest.raises(EgressDenied) as exc:
        gw.call(app.a.scope, _req(src, private), _build)
    assert "lineage_root_not_approved_sample" in exc.value.reasons
    with app.ctx.db.tenant_session(app.a.scope) as s:
        from omniocr.storage.repo import Repo

        child = app.ctx.store.put_bytes(
            Repo(s, app.a.scope),
            b"roi",
            kind="roi",
            media_type="image/png",
            parent_id=src,
            data_class="internal",
        )
        child_id = child.id
    with pytest.raises(EgressDenied) as exc:
        gw.call(app.a.scope, _req(child_id), _build)
    assert exc.value.reasons == ("private_lineage",)
    assert transport.calls == []


def test_cross_tenant_artifact_is_not_reachable(app, approved) -> None:
    src = _source_id(app, approved["res"])
    transport = RecordingTransport()
    with pytest.raises(EgressDenied) as exc:
        EgressGateway(app.ctx.db, approved["policy"], transport).call(app.b.scope, _req(src), _build)
    assert {"tenant_not_granted", "lineage_broken"} <= set(exc.value.reasons) and transport.calls == []


def test_kill_switch_credential_and_call_limit(app, approved, monkeypatch) -> None:
    src = _source_id(app, approved["res"])
    transport = RecordingTransport()
    gw = EgressGateway(app.ctx.db, approved["policy"], transport)
    monkeypatch.delenv("DEEPSEEK_API_KEY")
    with pytest.raises(EgressDenied, match="credential_unavailable"):
        gw.call(app.a.scope, _req(src), _build)
    monkeypatch.setenv("DEEPSEEK_API_KEY", FAKE_KEY)
    for _ in range(3):
        gw.call(app.a.scope, _req(src), _build)
    with pytest.raises(EgressDenied) as exc:
        gw.call(app.a.scope, _req(src), _build)
    assert exc.value.reasons == ("call_limit_reached",)
    (approved["root"] / "configs" / "approvals" / "A4.disabled").write_text("stop")
    with pytest.raises(EgressDenied) as exc:
        gw.call(app.a.scope, _req(src), _build)
    assert "kill_switch_engaged" in exc.value.reasons and "approval_missing" in exc.value.reasons
    assert len(transport.calls) == 3


def test_timeout_is_unknown_delivery_and_counts(app, approved) -> None:
    src = _source_id(app, approved["res"])
    transport = RecordingTransport(TransportTimeout("read timed out"))
    gw = EgressGateway(app.ctx.db, approved["policy"], transport)
    for _ in range(3):
        with pytest.raises(UnknownDelivery):
            gw.call(app.a.scope, _req(src), _build)
    with pytest.raises(EgressDenied, match="call_limit_reached"):
        gw.call(app.a.scope, _req(src), _build)
    assert [r.action for r in _audit(app)].count("egress.unknown_delivery") == 3


@pytest.mark.parametrize(
    "mutate,match",
    [
        ({"allowed_origin": "http://api.deepseek.com"}, "https origin"),
        ({"allowed_origin": "https://10.0.0.8"}, "IP literal"),
        ({"allowed_origin": "https://api.deepseek.com:8443"}, "https origin"),
        ({"allowed_origin": "https://ocr.internal"}, "public DNS"),
        ({"credential_ref": "DEEPSEEK_API_KEY"}, "env:NAME"),
        ({"enabled": True}, "lacks"),
        ({"allowed_path_ids": {"chat": "/../admin"}}, "absolute path"),
    ],
)
def test_registry_rejects_unsafe_entries(mutate, match) -> None:
    base = {
        "provider_id": "DS-CHAT",
        "transport_type": "deepseek_chat",
        "credential_ref": "env:DEEPSEEK_API_KEY",
        "allowed_origin": "https://api.deepseek.com",
        "allowed_path_ids": {"chat": "/chat/completions"},
    }
    with pytest.raises(ValueError, match=match):
        ProviderEntry.model_validate({**base, **mutate})


def test_registry_file_with_secret_value_is_rejected(tmp_path: Path) -> None:
    p = tmp_path / "providers.yaml"
    p.write_text("providers: []\n# key: sk-abcdefghijklmnopqrstuvwxyz\n", encoding="utf-8")
    with pytest.raises(RegistryError):
        load_providers(p)


def test_secret_never_renders(monkeypatch) -> None:
    monkeypatch.setenv("OMNI_TEST_SECRET", FAKE_KEY)
    sec = SecretRef("env:OMNI_TEST_SECRET").resolve()
    assert FAKE_KEY not in repr(sec) and FAKE_KEY not in str(sec) and FAKE_KEY not in f"{sec}"
    with pytest.raises(TypeError):
        pickle.dumps(sec)
    assert isinstance(sec, Secret)
    assert FAKE_KEY not in redact(f"upstream said Authorization: Bearer {FAKE_KEY}")


@pytest.mark.parametrize(
    "status,body,outcome",
    [
        (200, b"", "malformed"),
        (200, b'{"error": {"message": "quota"}}', "provider_error"),
        (
            200,
            json.dumps({"choices": [{"message": {"content": ""}, "finish_reason": "stop"}]}).encode(),
            "empty",
        ),
        (
            200,
            json.dumps({"choices": [{"message": {"content": "{}"}, "finish_reason": "length"}]}).encode(),
            "truncated",
        ),
        (
            200,
            json.dumps(
                {
                    "choices": [
                        {
                            "message": {"content": None, "tool_calls": [{"id": "t"}]},
                            "finish_reason": "tool_calls",
                        }
                    ]
                }
            ).encode(),
            "tool_call",
        ),
        (
            200,
            json.dumps(
                {"choices": [{"message": {"content": '{"a": "1", "a": "2"}'}, "finish_reason": "stop"}]}
            ).encode(),
            "malformed",
        ),
        (
            200,
            json.dumps(
                {"choices": [{"message": {"content": '{"other": "1"}'}, "finish_reason": "stop"}]}
            ).encode(),
            "malformed",
        ),
        (
            200,
            json.dumps(
                {"choices": [{"message": {"content": '{"contract_no": 5}'}, "finish_reason": "stop"}]}
            ).encode(),
            "malformed",
        ),
        (429, b"{}", "http_error"),
    ],
)
def test_chat_response_classification(status, body, outcome) -> None:
    assert parse_chat_response(status, body, ["contract_no"]).outcome == outcome


def test_concurrent_calls_never_exceed_quota(app, approved) -> None:
    import threading

    src = _source_id(app, approved["res"])
    transport = RecordingTransport()
    gw = EgressGateway(app.ctx.db, approved["policy"], transport)
    barrier = threading.Barrier(8)
    outcomes: list[str] = []

    def go() -> None:
        barrier.wait()
        try:
            gw.call(app.a.scope, _req(src), _build)
            outcomes.append("sent")
        except EgressDenied as exc:
            outcomes.append(",".join(exc.reasons))

    threads = [threading.Thread(target=go) for _ in range(8)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert outcomes.count("sent") == 3 and len(transport.calls) == 3
    assert outcomes.count("call_limit_reached") == 5


SENTINEL = "sk-unit-test-fake-key-SENTINEL-7f3a9c"


def test_secret_isolation_scan(app, approved, monkeypatch, caplog) -> None:
    """FR-33.1: drive every egress outcome with a sentinel key, then scan var/, every DB row, API
    responses, exception text and logs. The sentinel must appear nowhere except the outbound header."""
    import logging

    from fastapi.testclient import TestClient
    from sqlalchemy import text

    from omniocr.api.app import create_app
    from omniocr.egress.transport import TransportError
    from omniocr.storage.models import Base

    caplog.set_level(logging.DEBUG)
    monkeypatch.setenv("DEEPSEEK_API_KEY", SENTINEL)
    sid = _source_id(app, approved["res"])
    seen: list[str] = []
    ok = RecordingTransport()
    EgressGateway(app.ctx.db, approved["policy"], ok).call(app.a.scope, _req(sid), _build)
    assert ok.calls[0][1]["Authorization"] == f"Bearer {SENTINEL}"
    echo = RecordingTransport(TransportResponse(200, f'{{"error": "bad key {SENTINEL}"}}'.encode()))
    with pytest.raises(TransportError) as e1:
        EgressGateway(app.ctx.db, approved["policy"], echo).call(app.a.scope, _req(sid), _build)
    seen.append(repr(e1.value))
    boom = RecordingTransport(TransportError(f"connection reset while sending Bearer {SENTINEL}"))
    with pytest.raises(TransportError) as e2:
        EgressGateway(app.ctx.db, approved["policy"], boom).call(app.a.scope, _req(sid), _build)
    seen.append(repr(e2.value))
    with pytest.raises(EgressDenied) as e3:  # quota (3) now exhausted
        EgressGateway(app.ctx.db, approved["policy"], ok).call(app.a.scope, _req(sid), _build)
    seen.append(repr(e3.value))

    with TestClient(create_app(app.ctx), raise_server_exceptions=False) as c:
        h = {"Authorization": f"Bearer {app.a.api_key}"}
        for url in (
            "/api/v1/engines",
            f"/api/v1/jobs/{approved['res'].job_id}",
            "/api/v1/jobs",
            "/api/v1/reviews",
        ):
            r = c.get(url, headers=h)
            seen.append(r.text + json.dumps(dict(r.headers)))

    with app.ctx.db.system_session() as s:
        for table in Base.metadata.sorted_tables:
            for row in s.execute(text(f"SELECT * FROM {table.name}")):  # noqa: S608 - fixed metadata names
                seen.append(repr(tuple(row)))
    blobs = [p.read_bytes() for p in app.ctx.var_dir.rglob("*") if p.is_file()]
    seen.append(caplog.text)
    assert len(seen) > 20 and blobs
    assert not [x for x in seen if SENTINEL in x]
    assert not [b for b in blobs if SENTINEL.encode() in b]
    actions = [a.action for a in _audit(app)]
    assert actions.count("egress.sent") == 1 and actions.count("egress.failed") == 2


def test_operator_kill_switch_blocks_send_without_restart(app, approved) -> None:
    from omniocr.pipeline.kill_switch import KillSwitches

    src = _source_id(app, approved["res"])
    transport = RecordingTransport()
    gw = EgressGateway(app.ctx.db, approved["policy"], transport)
    ks = KillSwitches(app.ctx.db)
    sid = ks.engage("egress", _req(src).provider_id, "incident drill", "ops-oncall")
    with pytest.raises(EgressDenied) as exc:
        gw.call(app.a.scope, _req(src), _build)
    assert exc.value.reasons == ("kill_switch_engaged",) and transport.calls == []
    assert ks.release(sid, "ops-oncall") and not ks.release(sid, "ops-oncall")
    gw.call(app.a.scope, _req(src), _build)
    assert len(transport.calls) == 1
