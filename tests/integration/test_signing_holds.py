"""Review receipts distinguish two roles even when the date literals are identical."""

import pytest
from fastapi.testclient import TestClient
from tests.integration.test_glm_price_region import band_job
from tests.integration.test_mobile_band import run_page
from tests.integration.test_review_handoff import Api, _item, _principal

from omniocr.api.app import create_app

pytestmark = pytest.mark.integration


@pytest.mark.parametrize(
    "response,hold",
    [
        ("签约时间：2036年7月16日", None),
        ("签约时间：2036年7月18日", "different"),
        ("签署日期（甲方）：2036年7月16日", "multiple"),
        ("签约时间：2036年7月16日，签署时间（乙方）：2036年7月17日", "multiple"),
        ("签署日期：2036年7月", "unverified"),
    ],
)
def test_compare_calendar_before_accept(tmp_path, monkeypatch, response, hold):
    app, job, _, calls = band_job(
        tmp_path,
        monkeypatch,
        "签约时间：2036年7月16日",
        response,
        "签署日期：2036年7月19日",
        date_bands=True,
        price_bands=False,
    )
    try:
        assert len(calls) == 1
        key = _principal(app, "calendar-reviewer", {"reviewer"})[1]
        item = _item(app, job.job_id, "field:sign_date")
        with TestClient(create_app(app.ctx)) as http:
            api = Api(http, job.document_id)
            info = api.item(key, item)
            receipt = api.evidence(key, {"fields": ["sign_date"]}, item).json()
            assert receipt.get("signing_hold") == hold, receipt
            if hold == "multiple":
                options = next(h["date_band"]["options"] for h in receipt["hits"] if h.get("date_band"))
                assert any(o["label"].startswith(("甲方", "乙方")) for o in options)
            outcome = api.decide(
                key, item, info.headers["etag"], decision="accept", receipt_id=receipt["receipt_id"]
            )
            assert outcome.status_code == (422 if hold else 201), outcome.text
            if hold:
                assert outcome.json()["code"] == "INVALID_DECISION"
                assert api.item(key, item).json()["version"] == info.json()["version"]
                result = api.decide(
                    key, item, info.headers["etag"], decision="reject", receipt_id=receipt["receipt_id"]
                )
                assert result.status_code == 201, result.text
    finally:
        app.ctx.db.dispose()


@pytest.mark.parametrize("same", [True, False])
def test_party_only_must_confirm_even_when_identical(tmp_path, monkeypatch, same):
    day = "2033年6月28日"
    other = day if same else "2033年6月29日"
    line = f"签署日期（甲方）：{day}，乙方（签章）签订时间：{other}"
    app, job, sent = run_page(tmp_path, monkeypatch, line, [], False)
    try:
        assert not sent
        key = _principal(app, "signing-reader", {"reviewer"})[1]
        item = _item(app, job.job_id, "field:sign_date")
        with TestClient(create_app(app.ctx)) as http:
            api = Api(http, job.document_id)
            info = api.item(key, item)
            assert "DATE_SIGNATORY_ONLY" in info.json()["reason_codes"]
            receipt = api.evidence(key, {"fields": ["sign_date"]}, item).json()
            assert receipt["signing_hold"] == "party"
            hit = next(h for h in receipt["hits"] if "signing_roles" in h)
            roles = hit["signing_roles"]
            assert [r["primary"] for r in roles] == [True, False]
            assert all(r["party_only"] for r in roles)
            assert [line[slice(*r["span"])] for r in roles] == [day, other]
            assert roles[0]["span"] != roles[1]["span"]
            outcome = api.decide(
                key, item, info.headers["etag"], decision="accept", receipt_id=receipt["receipt_id"]
            )
            assert outcome.status_code == 422, outcome.text
            correction = api.decide(
                key,
                item,
                info.headers["etag"],
                decision="correct",
                value="2033-06-28",
                receipt_id=receipt["receipt_id"],
            )
            assert correction.status_code == 201, correction.text
    finally:
        app.ctx.db.dispose()
