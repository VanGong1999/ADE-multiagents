"""Cross-line spelling and a lost separator both require explicit, cited review."""

import pytest
from fastapi.testclient import TestClient
from tests.integration.test_mobile_band import run_page
from tests.integration.test_review_handoff import Api, _item, _principal

from omniocr.api.app import create_app

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("different", [True, False])
@pytest.mark.parametrize("field", ["amount", "sign_date"])
def test_regional_comparison_never_clears_review(tmp_path, monkeypatch, field, different):
    if field == "amount":
        lead = ["本合同价格为人民币（大写）捌万肆仟", "三佰元整（￥84,300.00元）（含税）"]
        response = ["本合同价格为人民币（大写）捌万肆仟叁佰元整", "（￥84,300.00元）（含税）"]
        if different:
            response[1] = response[1].replace("300", "500")
        code, value, band = "CNY_VARIANT_WORDS", "84300.00", "price_band"
    else:
        lead = "签约日期：2044.0307"
        response = ["签约日期：2044年3月8日" if different else "签约日期：2044年3月7日"]
        code, value, band = "DATE_SEPARATOR_MISSING", "2044-03-07", "date_band"
    app, job, sent = run_page(tmp_path, monkeypatch, lead, response)
    try:
        assert len(sent) == 1
        item = _item(app, job.job_id, "field:" + field)
        with TestClient(create_app(app.ctx)) as http:
            api = Api(http, job.document_id)
            reviews = 2 if field == "amount" else 1
            for n in range(reviews):
                key = _principal(app, "inspector-" + str(n), {"reviewer"})[1]
                info = api.item(key, item)
                assert code in info.json()["reason_codes"]
                assert info.json()["requires_second_review"] is (reviews == 2)
                receipt = api.evidence(key, {"fields": [field]}, item).json()
                assert any(hit.get(band) for hit in receipt["hits"]), receipt
                if field == "amount":
                    assert receipt["cny_check"]["continuation"]["raw"] == "三佰元整"
                else:
                    assert receipt["signing_hold"] == "separator"
                etag = info.headers["etag"]
                attempt = api.decide(key, item, etag, decision="accept", receipt_id=receipt["receipt_id"])
                assert attempt.status_code == 422, attempt.text
                decision = api.decide(
                    key, item, etag, decision="correct", value=value, receipt_id=receipt["receipt_id"]
                )
                assert decision.status_code == 201, decision.text
                assert decision.json()["status"] == (
                    "awaiting_second_review" if n + 1 < reviews else "resolved"
                )
    finally:
        app.ctx.db.dispose()
