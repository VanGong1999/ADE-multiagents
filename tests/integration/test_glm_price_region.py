"""Pinned GLM crop through a complete repair handoff and manual review."""

import io
import struct

import pytest
from fastapi.testclient import TestClient
from tests.conftest import _make_app
from tests.integration.test_dual_ocr import reply
from tests.integration.test_fr02_inputs import _result
from tests.integration.test_review_handoff import Api, _item, _principal

from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.data_factory.synth import written_cny_contract
from omniocr.engines.base import EngineResult, RawObservation
from omniocr.engines.contract_glm import ContractGLM, create_scope

pytestmark = pytest.mark.integration


def band_job(
    tmp_path,
    monkeypatch,
    first_line="服务报酬为人民币（大写）",
    response="服务报酬为人民币（大写）叁万零壹元整（￥30,001.00）",
    second_line=None,
    *,
    date_bands=False,
    price_bands=True,
    memory=True,
):
    doc = written_cny_contract("30001.00", "叁万零壹元整")
    path = tmp_path / "input.pdf"
    path.write_bytes(doc.pdf)
    folder = tmp_path / "grant"
    grant = create_scope(folder, [path], 18765, [0], 10, price_bands=price_bands, date_bands=date_bands)
    provider = ContractGLM(folder)
    calls = []

    async def mock(png, timeout):
        calls.append(struct.unpack(">II", png[16:24]))
        return reply(response)

    monkeypatch.setattr(provider, "_post", mock)
    monkeypatch.setattr("omniocr.engines.contract_glm._memory_available", lambda: memory)
    ctx = build_context(tmp_path / "work", profile="authorized-existing", glm=provider)
    app = _make_app(ctx)

    def first(page, timeout_s):
        observations = [RawObservation("line", first_line, [(200, 444), (860, 444), (860, 491), (200, 491)])]
        if second_line:
            observations.append(
                RawObservation("line", second_line, [(200, 510), (860, 510), (860, 552), (200, 552)])
            )
        return EngineResult(
            "E09",
            "fake",
            observations,
            b"{}",
            "application/json",
            "mock",
            lineage="tesseract",
        )

    monkeypatch.setattr(ctx.providers["E09"], "version", lambda: "fake")
    monkeypatch.setattr(ctx.providers["E09"], "recognize", first)
    assert not provider.permits_input(0, doc.sha256, grant.pages[doc.sha256]["0"])
    job = ctx.intake.submit(
        app.a.scope,
        "采购合同.pdf",
        io.BytesIO(doc.pdf),
        "price-band-routing",
        batch_key="band-review-demo-73",
        options={
            "engines": ["E09", "E02"],
            "mode": "audit",
            "native_text": "off",
            "languages": "chi_sim",
            "dpi": 200,
            "repair": "auto",
            "schema": {"template": "purchase_contract"},
        },
    )
    ctx.runner().run_until_idle()
    return app, job, provider, calls


def test_regional_reading_never_replaces_page_text(tmp_path, monkeypatch):
    app, job, provider, calls = band_job(tmp_path, monkeypatch)
    try:
        rec = _result(app, job.job_id, "recognize")
        assert set(rec["engines"]["0"]) == {"E09"}
        report = _result(app, job.job_id, "repair")
        assert len(calls) == 1 and calls[0][1] == 400, (calls, report)
        assert not provider.active()
        assert len(report["price_bands"]) == 1
        _, key = _principal(app, "regional", {"reviewer"})
        item = _item(app, job.job_id, "field:amount")
        with TestClient(create_app(app.ctx)) as http:
            api = Api(http, job.document_id)
            detail = api.item(key, item).json()
            assert detail["missing_source"] and not detail["source_field"]["normalized"]
            assert "30,001.00" not in str(detail)
            clue = detail["page_clues"][0]
            assert clue["price_band"]
            query = {"atoms": [clue["context_atom"]], "pages": [0], "adjacent": 2}
            assert "price_band" not in api.evidence(key, query).json()["hits"][0]
            hit = api.evidence(key, query, item).json()["hits"][0]
            assert hit["price_band"]["digits"] == "30,001.00"
            assert hit["price_band"]["status"] == "match" and "price_hint" not in hit
    finally:
        app.ctx.db.dispose()


def test_malformed_amount_retrieves_checked_band_and_rejects_stale_text(tmp_path, monkeypatch):
    from omniocr.storage.models import CandidateRow

    app, job, provider, calls = band_job(
        tmp_path, monkeypatch, "合同总价：12,O00.00元", "合同总价为人民币（大写）壹万模糊元整（￥12,000.00）"
    )
    try:
        assert len(calls) == 1
        report = _result(app, job.job_id, "repair")
        [band] = report["price_bands"]
        _, key = _principal(app, "malformed-price", {"reviewer"})
        item = _item(app, job.job_id, "field:amount")
        with TestClient(create_app(app.ctx)) as http:
            api = Api(http, job.document_id)
            detail = api.item(key, item)
            assert "NUMBER_UNPARSEABLE" in detail.json()["reason_codes"]
            query = {"fields": ["amount"]}
            receipt = api.evidence(key, query, item).json()
            result = receipt["hits"][0]["price_band"]
            assert result["status"] == "unpaired" and result["digits"] == "12,000.00"
            assert "computed" not in result and "words" not in result
            assert "price_band" not in api.evidence(key, query).text
            assert api.item(app.b.api_key, item).status_code == 404
            decision = api.decide(
                key, item, detail.headers["ETag"], decision="accept", receipt_id=receipt["receipt_id"]
            )
            assert decision.status_code == 422
            with app.ctx.db.tenant_session(app.a.scope) as session:
                candidate = session.get(CandidateRow, band["candidate_ids"][0])
                assert candidate.data["repair_accepted"] is False
                candidate.data = {
                    **candidate.data,
                    "text": candidate.data["text"].replace("12,000", "13,000"),
                }
            reread = api.evidence(key, query, item).json()
            assert all("price_band" not in h for h in reread["hits"])
    finally:
        app.ctx.db.dispose()


@pytest.mark.parametrize("stale", [False, True])
def test_price_receipt_revalidates_before_decision(tmp_path, monkeypatch, stale):
    from omniocr.storage.models import CandidateRow

    app, job, _, _ = band_job(
        tmp_path, monkeypatch, "合同总价：35,O00.00元", "合同总价为人民币（大写）叁万伍仟元整（￥35,000.00）"
    )
    try:
        [band] = _result(app, job.job_id, "repair")["price_bands"]
        _, key = _principal(app, "regional-final", {"reviewer"})
        item = _item(app, job.job_id, "field:amount")
        with TestClient(create_app(app.ctx)) as http:
            api = Api(http, job.document_id)
            detail = api.item(key, item)
            receipt = api.evidence(key, {"fields": ["amount"]}, item).json()
            assert receipt["hits"][0]["price_band"]["status"] == "match"
            if stale:
                with app.ctx.db.tenant_session(app.a.scope) as session:
                    candidate = session.get(CandidateRow, band["candidate_ids"][0])
                    candidate.data = {**candidate.data, "text": "changed"}
            decision = api.decide(
                key, item, detail.headers["ETag"], decision="reject", receipt_id=receipt["receipt_id"]
            )
            assert decision.status_code == (409 if stale else 201)
            if stale:
                assert "EVIDENCE_NOT_OBSERVED" in decision.text
    finally:
        app.ctx.db.dispose()


@pytest.mark.parametrize(("digits", "status"), [("30,001.00", "match"), ("30,007.00", "mismatch")])
def test_role_and_independent_digits_are_reviewed_separately(tmp_path, monkeypatch, digits, status):
    app, job, _, calls = band_job(
        tmp_path,
        monkeypatch,
        "2.11 技术服务报酬总额为人民币（大写）叁万零字迹元整",
        "2.11 技术服务报酬总额为人民币（大写）叁万零壹元整（￥30,001.00）（含税）"
        "，其中，不含税价为￥28,000.00",
        f"（￥{digits}）（含税），其中，不含税价为人民币",
    )
    try:
        assert len(calls) == 1
        _, key = _principal(app, "two-readings", {"reviewer"})
        item = _item(app, job.job_id, "field:amount")
        with TestClient(create_app(app.ctx)) as http:
            api = Api(http, job.document_id)
            detail = api.item(key, item)
            assert detail.status_code == 200
            clue = detail.json()["page_clues"][0]
            assert clue["price_band"] and clue["term"] == "技术服务报酬总额"
            query = {"atoms": [clue["context_atom"]], "pages": [0], "adjacent": 2}
            receipt = api.evidence(key, query, item).json()
            pair = receipt["hits"][0]["price_band"]
            assert pair["role"] == "gross" and pair["status"] == "match"
            assert "28,000" not in str(pair)
            assert pair["first_read"] == dict(
                atom_id=receipt["hits"][1]["atom_id"], digits=digits, status=status
            )
            assert detail.json()["source_field"]["normalized"] is None
            blocked = api.decide(
                key, item, detail.headers["etag"], decision="accept", receipt_id=receipt["receipt_id"]
            )
            assert blocked.status_code == 422
            decision = api.decide(
                key, item, detail.headers["etag"], decision="reject", receipt_id=receipt["receipt_id"]
            )
            assert decision.status_code == 201
    finally:
        app.ctx.db.dispose()


def test_inline_gross_number_conflict_is_visible_without_a_draft(tmp_path, monkeypatch):
    first = "4.13 本合同价格为人民币（大写）叁万零字元整（￥30,007.00）（含税），其中，不含税价为人民币"
    region = (
        "4.13 本合同价格为人民币（大写）叁万零壹元整（￥30,001.00）（含税），其中，"
        "不含税价为人民币￥28,000.00"
    )
    app, job, _, calls = band_job(tmp_path, monkeypatch, first, region)
    try:
        assert len(calls) == 1
        _, key = _principal(app, "inline-gross", {"reviewer"})
        item = _item(app, job.job_id, "field:amount")
        with TestClient(create_app(app.ctx)) as http:
            api = Api(http, job.document_id)
            detail = api.item(key, item)
            clue = detail.json()["page_clues"][0]
            query = {"atoms": [clue["context_atom"]], "pages": [0], "adjacent": 2}
            receipt = api.evidence(key, query, item).json()
            hit = receipt["hits"][0]
            assert "price_hint" not in hit
            assert hit["price_band"]["first_read"] == dict(
                atom_id=hit["atom_id"], digits="30,007.00", status="mismatch"
            )
            assert hit["price_band"]["status"] == "match"
            decision = api.decide(
                key, item, detail.headers["etag"], decision="reject", receipt_id=receipt["receipt_id"]
            )
            assert decision.status_code == 201
    finally:
        app.ctx.db.dispose()


def test_tax_conflict_prevents_draft_despite_matching_engines(tmp_path, monkeypatch):
    lead = "3.2 技术服务报酬总额为人民币（大写）叁万零字元整"
    gross = "（￥30,001.00）（含税），其中，不含税价为人民币"
    region = lead.replace("字", "壹") + gross + "28,000.00元，增值税额为2,000.00元"
    app, job, _, calls = band_job(tmp_path, monkeypatch, lead, region, gross)
    try:
        assert len(calls) == 1
        _, key = _principal(app, "tax-review", {"reviewer"})
        item = _item(app, job.job_id, "field:amount")
        with TestClient(create_app(app.ctx)) as http:
            api = Api(http, job.document_id)
            detail = api.item(key, item)
            clue = detail.json()["page_clues"][0]
            query = {"atoms": [clue["context_atom"]], "pages": [0], "adjacent": 2}
            receipt = api.evidence(key, query, item).json()
            pair = receipt["hits"][0]["price_band"]
            assert pair["first_read"]["status"] == pair["status"] == "match"
            assert pair["tax_status"] == "mismatch" and pair["tax_sum"] == "30000.00"
            assert all("price_hint" not in hit for hit in receipt["hits"])
            assert detail.json()["source_field"]["normalized"] is None
            decision = api.decide(
                key, item, detail.headers["etag"], decision="reject", receipt_id=receipt["receipt_id"]
            )
            assert decision.status_code == 201
    finally:
        app.ctx.db.dispose()
