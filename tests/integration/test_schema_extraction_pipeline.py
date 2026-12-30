"""Schema-pinned jobs run the hybrid extraction engine through the normal pipeline (FR-17, FR-33.3)."""

from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from omniocr.agent_runtime.planner import PlanRevision
from omniocr.data_factory.synth import generate
from omniocr.extraction.context import Chunk
from omniocr.extraction.providers import DeepSeekChatExtractor, ProposeEnv, Reply, ScriptedTextLLM
from omniocr.intake.service import OptionsRejected
from omniocr.schema.compiler import CompiledSchema
from omniocr.storage.models import Invocation, PlanRevisionRow, ReviewItem, RevisionRow, ToolCall
from omniocr.storage.repo import Repo

SCHEMA = {"schema": {"template": "purchase_contract"}}


def _rows(app, model, job_id):
    with app.ctx.db.tenant_session(app.a.scope) as s:
        return s.execute(select(model).where(model.job_id == job_id)).scalars().all()


def _bundle(app, job_id):
    [rev] = _rows(app, RevisionRow, job_id)
    return rev.ir


def _plan(app, job_id) -> PlanRevision:
    [row] = _rows(app, PlanRevisionRow, job_id)
    return PlanRevision.from_json(row.plan)


def test_rules_extraction_with_pinned_schema(app_any) -> None:
    app = app_any
    doc = generate(7)
    truth = doc.ground_truth["fields"]
    res = app.submit(doc, "rules", options=SCHEMA)
    app.ctx.runner().run_until_idle()
    bundle = _bundle(app, res.job_id)
    fields = {f["name"]: f for f in bundle["fields"]}
    assert fields["contract_no"]["raw"] == truth["contract_no"]
    assert fields["party_a"]["raw"] == truth["party_a"]
    assert fields["amount"]["normalized"] == truth["amount"].replace(",", "")
    assert fields["sign_date"]["normalized"] == truth["date"]
    assert fields["signer"]["raw"] == truth["signer"]
    for f in fields.values():
        assert f["p_correct"] is None and f["disposition"] != "accepted"
        if f["raw"] is not None:
            assert f["evidence"] and f["provenance"]["kind"] in ("literal", "normalized")
            assert all(ev["revision"] == 1 for ev in f["evidence"])
    assert fields["amount"]["disposition"] == "needs_review"
    assert "CRITICAL_FIELD_REQUIRES_REVIEW" in fields["amount"]["reasons"]
    reviews = _rows(app, ReviewItem, res.job_id)
    assert not any("FIELD_EVIDENCE_TEXT_MISMATCH" in r.reason_codes for r in reviews)
    assert not any(any(c.startswith("FIELD_UNGROUNDED") for c in r.reason_codes) for r in reviews)
    ext = bundle["extraction"]
    assert ext["schema_pin"]["source"] == "template" and ext["providers"] == ["rules"]
    assert ext["failed_chunks"] == [] and ext["chunks"] >= 1
    invs = [i for i in _rows(app, Invocation, res.job_id) if i.tool == "extract.fields"]
    assert invs and all(i.provider == "rules" and i.state == "succeeded" for i in invs)
    assert "egress.deepseek" not in _plan(app, res.job_id).node("extract").tools


def test_model_fabrication_is_not_published(app) -> None:
    doc = generate(8)
    truth = doc.ground_truth["fields"]

    def respond(prompt: str, chunk: Chunk, focus: tuple[str, ...]) -> bytes:
        amount_line = next(u for u in chunk.units if "金额" in u.text)
        no_line = next(u for u in chunk.units if "合同编号" in u.text)
        return json.dumps(
            {
                "fields": [
                    {"path": "amount", "value": "999999.00", "atoms": [amount_line.atom_id]},
                    {"path": "contract_no", "value": truth["contract_no"], "atoms": [no_line.atom_id]},
                    {"path": "signer", "value": "王五", "atoms": []},
                ]
            },
            ensure_ascii=False,
        ).encode()

    llm = ScriptedTextLLM(respond)
    app.ctx.extractors["llm_fixture"] = llm
    res = app.submit(doc, "llm", options={**SCHEMA, "extractors": ["rules", "llm_fixture"]})
    app.ctx.runner().run_until_idle()
    fields = {f["name"]: f for f in _bundle(app, res.job_id)["fields"]}
    assert fields["amount"]["normalized"] == truth["amount"].replace(",", "")
    assert "999999.00" not in json.dumps(fields["amount"]["alternatives"])
    assert fields["contract_no"]["sources"] == ["llm_fixture", "rules"]
    assert fields["signer"]["raw"] == truth["signer"] and fields["signer"]["sources"] == ["rules"]
    assert llm.calls and all(focus == () or isinstance(focus, tuple) for _, focus in llm.calls)
    by_provider = {i.provider for i in _rows(app, Invocation, res.job_id) if i.tool == "extract.fields"}
    assert by_provider == {"rules", "llm_fixture"}


def test_requested_but_unconfigured_extractor_fails_visibly(app) -> None:
    res = app.submit(generate(9), "ds", options={**SCHEMA, "extractors": ["DS-CHAT"]})
    app.ctx.runner().run_until_idle()
    assert "egress.deepseek" in _plan(app, res.job_id).node("extract").tools
    bundle = _bundle(app, res.job_id)
    assert bundle["extraction"]["failed_chunks"]
    assert {c["error"] for c in bundle["extraction"]["failed_chunks"]} == {"EXTRACTOR_UNAVAILABLE"}
    for f in bundle["fields"]:
        assert f["raw"] is None and "EXTRACTION_INCOMPLETE" in f["reasons"]


class _RemoteStub:
    provider_id = "DS-CHAT"
    remote = True
    version = "stub/1"

    def __init__(self) -> None:
        self.calls = 0

    def propose(
        self, chunk: Chunk, schema: CompiledSchema, env: ProposeEnv, focus: tuple[str, ...] = ()
    ) -> Reply:
        self.calls += 1
        env.put_context(chunk.render().encode())
        return Reply(b'{"fields": []}')


@pytest.fixture
def offline_a4(monkeypatch):
    """Only stub providers. Never load a real approval or change the egress gateway."""
    monkeypatch.setattr(
        "omniocr.agent_runtime.broker.active_approval", lambda key: object() if key == "A4" else None
    )


def test_stub_is_denied_without_a4(app, monkeypatch) -> None:
    monkeypatch.setattr("omniocr.agent_runtime.broker.active_approval", lambda key: None)
    stub = _RemoteStub()
    app.ctx.extractors["DS-CHAT"] = stub
    res = app.submit(generate(10), "no-a4", options={**SCHEMA, "extractors": ["rules", "DS-CHAT"]})
    app.ctx.runner().run_until_idle()
    errors = {c["error"] for c in _bundle(app, res.job_id)["extraction"]["failed_chunks"]}
    assert "TOOL_DENIED:approval_A4_missing" in errors and stub.calls == 0
    assert not [i for i in _rows(app, Invocation, res.job_id) if i.provider == "DS-CHAT"]


def test_remote_extractor_goes_through_broker_and_ledger(app, offline_a4) -> None:
    stub = _RemoteStub()
    app.ctx.extractors["DS-CHAT"] = stub
    res = app.submit(generate(10), "remote", options={**SCHEMA, "extractors": ["rules", "DS-CHAT"]})
    app.ctx.runner().run_until_idle()
    calls = [c for c in _rows(app, ToolCall, res.job_id) if c.tool == "egress.deepseek"]
    assert calls and all(c.requested_by == "coordinator" for c in calls)
    allowed = [c for c in calls if c.decision == "allow"]
    assert len(allowed) == stub.calls
    remote = [i for i in _rows(app, Invocation, res.job_id) if i.provider == "DS-CHAT"]
    assert remote and all(i.delivery == "remote" and i.state == "succeeded" for i in remote)


def test_remote_call_records_its_assembled_context_as_the_receipt(app, offline_a4) -> None:
    """FR-37.2/37.5: the ledger receipt lists exactly the atoms that were assembled for the call."""
    stub = _RemoteStub()
    app.ctx.extractors["DS-CHAT"] = stub
    res = app.submit(generate(10), "receipt", options={**SCHEMA, "extractors": ["rules", "DS-CHAT"]})
    app.ctx.runner().run_until_idle()
    bundle = _bundle(app, res.job_id)
    atoms = {a["atom_id"] for p in bundle["document"]["pages"] for a in p["atoms"]}
    asm = bundle["extraction"]["context_assembly"]
    assert asm and all(a["outcome"] == "ok" and not a["omitted"] for a in asm)
    cap = app.ctx.profile.budgets.context_tokens
    assert all(a["usage"]["tokens_upper_bound"] <= cap for a in asm)
    remote = [i for i in _rows(app, Invocation, res.job_id) if i.provider == "DS-CHAT"]
    assert len(remote) == stub.calls == len(asm)
    by_digest = {a["wire_digest"]: a for a in asm}
    for inv in remote:
        assert inv.wire_digest in by_digest
        assert sorted(inv.materialized) == sorted(by_digest[inv.wire_digest]["materialized"])
        assert set(inv.materialized) <= atoms


def test_deepseek_receipt_hashes_the_final_serialized_request(app, offline_a4) -> None:
    """The final provider JSON includes model/schema/envelope bytes absent from the assembly JSON."""

    class OfflineGateway:
        def __init__(self):
            self.entry = SimpleNamespace(
                effective_model_identity="offline-fixture",
                rate_profile=SimpleNamespace(max_request_bytes=1 << 20),
            )
            self.policy = SimpleNamespace(providers={"DS-CHAT": self.entry})
            self.bodies = []

        def call(self, scope, req, build, *, on_send=None):
            with app.ctx.db.tenant_session(scope) as s:
                inputs = [
                    app.ctx.store.read(Repo(s, scope), aid, include_hidden=True)[1]
                    for aid in req.input_artifact_ids
                ]
            body, _ = build(inputs, req.params)
            if on_send is not None:
                on_send(body)
            self.bodies.append(body)
            return SimpleNamespace(
                status=200,
                body=b'{"choices":[{"message":{"content":"{\\"fields\\":[]}"}}]}',
                decision=SimpleNamespace(provider=self.entry),
            )

        def record_usage(self, provider, input_tokens, output_tokens):
            pass

    gateway = OfflineGateway()
    app.ctx.extractors["DS-CHAT"] = DeepSeekChatExtractor(gateway)
    result = app.submit(generate(10), "wire-receipt", options={**SCHEMA, "extractors": ["DS-CHAT"]})
    app.ctx.runner().run_until_idle()
    remote = [i for i in _rows(app, Invocation, result.job_id) if i.provider == "DS-CHAT"]
    assert remote and len(remote) == len(gateway.bodies)
    assert all(i.state == "succeeded" for i in remote)
    assert {i.wire_digest for i in remote} == {hashlib.sha256(b).hexdigest() for b in gateway.bodies}


def test_remote_context_over_budget_is_refused_before_sending(app, offline_a4) -> None:
    stub = _RemoteStub()
    app.ctx.extractors["DS-CHAT"] = stub
    budgets = app.ctx.profile.budgets.model_copy(update={"context_tokens": 600})
    app.ctx.profile = app.ctx.profile.model_copy(update={"budgets": budgets})
    res = app.submit(generate(11), "tiny", options={**SCHEMA, "extractors": ["rules", "DS-CHAT"]})
    app.ctx.runner().run_until_idle()
    assert stub.calls == 0
    extraction = _bundle(app, res.job_id)["extraction"]
    assert {a["code"] for a in extraction["context_assembly"]} == {"CONTEXT_REQUIRED_UNIT_TOO_LARGE"}
    assert "CONTEXT_REQUIRED_UNIT_TOO_LARGE" in {c["error"] for c in extraction["failed_chunks"]}
    assert not [i for i in _rows(app, Invocation, res.job_id) if i.provider == "DS-CHAT"]


def test_remote_extractor_cannot_run_without_plan_grant(app) -> None:
    """A provider registered in the deployment is still unreachable unless the job's pinned plan opted in."""
    stub = _RemoteStub()
    app.ctx.extractors["DS-CHAT"] = stub
    res = app.submit(generate(12), "no-opt-in", options=SCHEMA)
    app.ctx.runner().run_until_idle()
    assert stub.calls == 0
    assert not [c for c in _rows(app, ToolCall, res.job_id) if c.tool == "egress.deepseek"]


@pytest.mark.parametrize(
    "options,match",
    [
        ({"extractors": ["rules"]}, "need a schema"),
        ({**SCHEMA, "extractors": ["gpt"]}, "distinct values"),
        ({**SCHEMA, "extractors": ["rules", "rules"]}, "distinct values"),
        ({**SCHEMA, "extractors": []}, "distinct values"),
    ],
)
def test_extractor_options_are_validated(app, options, match) -> None:
    with pytest.raises(OptionsRejected, match=match):
        app.submit(generate(13), None, options=options)
