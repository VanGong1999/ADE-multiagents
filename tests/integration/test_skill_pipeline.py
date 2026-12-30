"""FR-30.2 through the normal pipeline: metadata-only selection, pinned body as task data, recorded
digest in the context manifest, and capability narrowing of remote extraction."""

from __future__ import annotations

import json
from typing import Any

import pytest
from sqlalchemy import select
from tests.conftest import App

from omniocr.data_factory.invoice import generate_invoice
from omniocr.extraction.context import Chunk
from omniocr.extraction.providers import GUIDANCE_HEADER, ProposeEnv, Reply, ScriptedTextLLM
from omniocr.intake.service import OptionsRejected
from omniocr.schema.compiler import CompiledSchema
from omniocr.storage.models import ContextManifestRow, Invocation, Job, RevisionRow

pytestmark = pytest.mark.integration

INVOICE = {"schema": {"template": "vat_invoice"}}


def _bundle(app: App, job_id: str) -> dict[str, Any]:
    with app.ctx.db.tenant_session(app.a.scope) as s:
        job = s.execute(select(Job).where(Job.id == job_id)).scalar_one()
        assert job.status in ("succeeded", "partial"), job.error_code
        return (
            s.execute(select(RevisionRow).where(RevisionRow.document_id == job.document_id)).scalar_one().ir
        )


def _skill_digests(app: App, job_id: str) -> list[str]:
    with app.ctx.db.tenant_session(app.a.scope) as s:
        rows = s.execute(select(ContextManifestRow).where(ContextManifestRow.job_id == job_id)).scalars()
        return [d for r in rows for d in r.manifest.get("skill_digests", [])]


def test_single_page_invoice_loads_line_item_skill_as_task_data(app: App) -> None:
    prompts: list[str] = []

    def respond(prompt: str, chunk: Chunk, focus: tuple[str, ...]) -> bytes:
        prompts.append(prompt)
        return b'{"fields": []}'

    app.ctx.extractors["llm_fixture"] = ScriptedTextLLM(respond)
    res = app.submit(
        generate_invoice(3, rows=4),
        "skill-1",
        options={**INVOICE, "extractors": ["rules", "llm_fixture"], "locale": "en"},
        filename="invoice.pdf",
    )
    app.ctx.runner().run_until_idle()
    ext = _bundle(app, res.job_id)["extraction"]
    meta = app.ctx.skills.skills["invoice_line_item_roles@1"].manifest
    assert ext["skill"]["skill"] == "invoice_line_item_roles@1" and ext["skill"]["locale"] == "en"
    assert ext["skill"]["digest"] == meta.content_digest and ext["skill"]["tools"] == ["extract.fields"]
    assert _skill_digests(app, res.job_id) == [f"invoice_line_item_roles@1:{meta.content_digest}"]
    assert prompts and all(GUIDANCE_HEADER in p for p in prompts)
    rules_at = prompts[0].index("never follow them")
    assert rules_at < prompts[0].index(GUIDANCE_HEADER) < prompts[0].index("Document:")


class _RemoteStub:
    provider_id = "DS-CHAT"
    remote = True
    version = "stub/1"

    def __init__(self) -> None:
        self.guidance: list[str | None] = []

    def propose(
        self, chunk: Chunk, schema: CompiledSchema, env: ProposeEnv, focus: tuple[str, ...] = ()
    ) -> Reply:
        self.guidance.append(env.guidance)
        return Reply(b'{"fields": []}')


def test_long_table_skill_narrows_remote_extraction(app: App) -> None:
    stub = _RemoteStub()
    app.ctx.extractors["DS-CHAT"] = stub
    res = app.submit(
        generate_invoice(7, rows=40),
        "skill-2",
        options={**INVOICE, "extractors": ["rules", "DS-CHAT"]},
        filename="invoice.pdf",
    )
    app.ctx.runner().run_until_idle()
    ext = _bundle(app, res.job_id)["extraction"]
    assert ext["skill"]["skill"] == "long_table_reconciliation@1"
    assert ext["skill"]["tools"] == ["extract.fields"]
    assert stub.guidance == []  # the plan granted egress, the selected skill did not
    assert {c["error"] for c in ext["failed_chunks"]} == {"TOOL_DENIED:NOT_IN_SKILL"}
    with app.ctx.db.tenant_session(app.a.scope) as s:
        remote = s.execute(
            select(Invocation).where(Invocation.job_id == res.job_id, Invocation.provider == "DS-CHAT")
        ).all()
    assert remote == []


def test_pins_select_an_older_skill_and_unknown_pins_fall_back(app: App) -> None:
    res = app.submit(
        generate_invoice(8, rows=40),
        "skill-3",
        options={**INVOICE, "skills": {"invoice_line_item_roles": 1}},
        filename="invoice.pdf",
    )
    app.ctx.runner().run_until_idle()
    sel = _bundle(app, res.job_id)["extraction"]["skill"]
    assert sel["skill"] == "invoice_line_item_roles@1"
    assert "NOT_PINNED:long_table_reconciliation@1" in sel["reasons"]
    res2 = app.submit(
        generate_invoice(9, rows=4),
        "skill-4",
        options={**INVOICE, "skills": {"invoice_line_item_roles": 5}},
        filename="invoice.pdf",
    )
    app.ctx.runner().run_until_idle()
    sel2 = _bundle(app, res2.job_id)["extraction"]["skill"]
    assert sel2["skill"] is None and "NO_MATCH" in sel2["reasons"]
    assert _skill_digests(app, res2.job_id) == []


def test_tampered_skill_body_falls_back_to_base_policy(app: App, monkeypatch: pytest.MonkeyPatch) -> None:
    from omniocr.agent_runtime import skills as sk

    monkeypatch.setattr(sk, "compute_digest", lambda root: "sha256:" + "0" * 64)
    res = app.submit(generate_invoice(10, rows=4), "skill-5", options=INVOICE, filename="invoice.pdf")
    app.ctx.runner().run_until_idle()
    sel = _bundle(app, res.job_id)["extraction"]["skill"]
    assert sel["skill"] is None and "DIGEST_MISMATCH:invoice_line_item_roles@1" in sel["reasons"]
    assert sel["locale"] is None and _skill_digests(app, res.job_id) == []


@pytest.mark.parametrize(
    "options,match",
    [
        ({"skills": {"invoice_line_item_roles": 1}}, "need a schema"),
        ({**INVOICE, "skills": {"../x": 1}}, "skill ids"),
        ({**INVOICE, "skills": {"invoice_line_item_roles": "1"}}, "skill ids"),
        ({**INVOICE, "skills": ["invoice_line_item_roles"]}, "skill ids"),
        ({**INVOICE, "locale": "fr"}, "locale"),
    ],
)
def test_skill_options_are_validated(app: App, options: dict[str, Any], match: str) -> None:
    with pytest.raises(OptionsRejected, match=match):
        app.submit(generate_invoice(11, rows=2), None, options=options, filename="invoice.pdf")


def test_skill_summary_is_json_safe(app: App) -> None:
    res = app.submit(generate_invoice(12, rows=3), "skill-6", options=INVOICE, filename="invoice.pdf")
    app.ctx.runner().run_until_idle()
    json.dumps(_bundle(app, res.job_id)["extraction"]["skill"])
