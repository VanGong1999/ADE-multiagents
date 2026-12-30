"""The regional comparison is review evidence only and must follow the exact receipt."""

import pytest
from fastapi.testclient import TestClient
from tests.integration.test_fr02_inputs import _result
from tests.integration.test_mobile_band import run_page
from tests.integration.test_review_handoff import Api, _h, _item, _principal

from omniocr.api.app import create_app

pytestmark = pytest.mark.integration
LEAD = "协议费用总额为人民币_16680.00元（含税），（大写：壹万陆仟陆"
TAIL = "佰捌拾元整），增值税税率见附件。"


def test_held_agreement_receipt_after_local_recheck(tmp_path, monkeypatch):
    app, job, sent = run_page(tmp_path, monkeypatch, [LEAD.replace("陆仟", "陆任"), TAIL], [LEAD, TAIL])
    try:
        report = _result(app, job.job_id, "repair")
        assert len(sent) == len(report["price_bands"]) == 1
        item = _item(app, job.job_id, "field:amount")
        _, key = _principal(app, "fee-reviewer", {"reviewer"})
        with TestClient(create_app(app.ctx)) as client:
            api = Api(client, job.document_id)
            orig = api.item(key, item)
            detail = orig.json()
            assert detail["source_field"]["normalized"] is None
            assert {"CNY_AGREEMENT_SCOPE", "CNY_WORDS_UNREADABLE"} <= set(detail["reason_codes"])
            seen = api.evidence(key, {"fields": ["amount"], "adjacent": 1}, item).json()
            check = seen["cny_check"]
            assert check["status"] == "unreadable"
            assert check["digits_atom"] == check["words_atom"] != check["continuation"]["atom"]
            assert check["continuation"]["raw"] == "佰捌拾元整"
            assert seen["coverage"]["complete"]
            [band] = [hit["price_band"] for hit in seen["hits"] if "price_band" in hit]
            assert (band["engine"], band["digits"], band["status"]) == ("E10", "16680.00", "unpaired")
            assert band["markers"] and not band.get("computed")
            rid = seen["receipt_id"]
            assert (
                client.get(f"/api/v1/reviews/{item}/receipts/{rid}/bands/0", headers=_h(key)).content
                == sent[0]
            )
            blocked = api.decide(key, item, orig.headers["etag"], decision="accept", receipt_id=rid)
            assert (blocked.status_code, blocked.json()["code"]) == (422, "INVALID_DECISION")
            assert not api.item(key, item).json()["decisions"]
    finally:
        app.ctx.db.dispose()


def test_closed_agreement_does_not_trigger_uncertainty_crop(tmp_path, monkeypatch):
    app, job, sent = run_page(tmp_path, monkeypatch, [LEAD, "佰捌拾元整）。"], [LEAD, TAIL])
    try:
        assert not sent
        item = _item(app, job.job_id, "field:amount")
        _, key = _principal(app, "fee-reviewer", {"reviewer"})
        with TestClient(create_app(app.ctx)) as client:
            api = Api(client, job.document_id)
            orig = api.item(key, item).json()
            assert orig["source_field"]["normalized"] == "16680.00"
            assert "CNY_AGREEMENT_SCOPE" not in orig["reason_codes"]
            seen = api.evidence(key, {"fields": ["amount"], "adjacent": 1}, item).json()
            assert seen["cny_check"]["status"] == "match"
            assert not any(h.get("price_band") for h in seen["hits"])
    finally:
        app.ctx.db.dispose()


def test_manual_total_only_effective_after_new_receipt_and_independent_approval(tmp_path, monkeypatch):
    damaged = LEAD.replace("16680", "16690")
    app, job, sent = run_page(tmp_path, monkeypatch, [damaged, TAIL], [LEAD, TAIL])
    try:
        assert len(sent) == 1
        item = _item(app, job.job_id, "field:amount")
        _, first = _principal(app, "fee-first", {"reviewer"})
        _, second = _principal(app, "fee-second", {"reviewer"})
        with TestClient(create_app(app.ctx)) as client:
            api = Api(client, job.document_id)

            def result(view):
                response = client.get(
                    f"/api/v1/jobs/{job.job_id}/result", params={"view": view}, headers=_h(first)
                )
                assert response.status_code == 200
                return next(f for f in response.json()["fields"] if f["name"] == "amount")

            def correct(key, tag, receipt):
                return api.decide(key, item, tag, decision="correct", value="16680.00", receipt_id=receipt)

            initial = result("extracted")
            assert initial["normalized"] is None and initial["cny_check"]["status"] == "mismatch"
            query = {"fields": ["amount"], "adjacent": 1}
            seen = api.evidence(first, query, item).json()
            assert seen["cny_check"]["computed"] == "16680.00"
            assert any(hit.get("price_band", {}).get("digits") == "16680.00" for hit in seen["hits"])
            proposal = correct(first, api.item(first, item).headers["etag"], seen["receipt_id"])
            assert proposal.status_code == 201 and proposal.json()["status"] == "awaiting_second_review"
            assert result("reviewed") == initial
            tag = proposal.headers["etag"]
            assert correct(second, tag, seen["receipt_id"]).status_code == 409
            fresh = api.evidence(second, query, item).json()
            assert fresh["receipt_id"] != seen["receipt_id"] and fresh["coverage"]["complete"]
            approved = correct(second, tag, fresh["receipt_id"])
            assert approved.status_code == 201 and approved.json()["status"] == "resolved"
            assert result("reviewed")["normalized"] == "16680.00"
            assert result("extracted") == initial
    finally:
        app.ctx.db.dispose()
