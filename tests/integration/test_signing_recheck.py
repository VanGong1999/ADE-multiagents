"""A single physical line may hold two distinct signatures, including on a regional reread."""

import pytest
from fastapi.testclient import TestClient
from tests.integration.test_glm_price_region import band_job
from tests.integration.test_mobile_band import run_page
from tests.integration.test_review_handoff import Api, _item, _principal

from omniocr.api.app import create_app

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("mobile", [True, False])
def test_two_signatures_on_one_reread_line(tmp_path, monkeypatch, mobile):
    first = "签署日期：2028年11月31日"
    response = "甲方签订时间：2028年11月3日 乙方签约日期：2028年11月5日"
    if mobile:
        app, job, calls = run_page(tmp_path, monkeypatch, first, [response])
    else:
        app, job, _, calls = band_job(
            tmp_path, monkeypatch, first, response, date_bands=True, price_bands=False
        )
    try:
        assert len(calls) == 1
        _, key = _principal(app, "signature", {"reviewer"})
        item = _item(app, job.job_id, "field:sign_date")
        with TestClient(create_app(app.ctx)) as http:
            api = Api(http, job.document_id)
            detail = api.item(key, item).json()
            assert "DATE_INVALID" in detail["reason_codes"] and "2028-11-05" not in str(detail)
            receipt = api.evidence(key, {"fields": ["sign_date"]}, item).json()
            band = next(h["date_band"] for h in receipt["hits"] if h.get("date_band"))
            assert band["status"] == "multiple" and "normalized" not in band and "comparison" not in band
            assert [(o["line"], o["label"], o["normalized"]) for o in band["options"]] == [
                (1, "甲方签订时间", "2028-11-03"),
                (1, "乙方签约日期", "2028-11-05"),
            ]
            if mobile:
                assert [m["line"] for m in band["markers"]] == [1]
            else:
                assert "markers" not in band
            assert api.item(key, item).json()["source_field"]["normalized"] is None
    finally:
        app.ctx.db.dispose()
