"""Local dual-engine routing and proof replay for declared totals with an inclusion list."""

import pytest
from fastapi.testclient import TestClient
from tests.integration.test_gross_handoff import _gross_job
from tests.integration.test_review_handoff import Api, _h, _item, _principal

from omniocr.api.app import create_app
from omniocr.storage.models import CandidateRow


@pytest.mark.integration
@pytest.mark.parametrize("change", [False, True])
def test_review_costs_after_high_res(tmp_path, monkeypatch, change):
    lines = (
        "4.8 本合同价格为人民币（大写）贰拾万陆仟叁佰伍拾元整",
        "（￥206,350.00）（含税），本合同价格包括运输及材料费用。",
    )
    with (
        _gross_job(tmp_path, monkeypatch, aligned=True, printed_rows=lines) as (app, job, band),
        TestClient(create_app(app.ctx), headers=_h(app.a.api_key)) as c,
    ):
        keys = [_principal(app, f"scope-review-{i}", {"reviewer"})[1] for i in range(2)]
        api = Api(c, job.document_id)
        item = _item(app, job.job_id, "field:amount")
        assert band["engine"] == "E10"
        for n, key in enumerate(keys):
            info = api.item(key, item)
            assert "CNY_COST_SCOPE" in info.json()["reason_codes"]
            receipt = api.evidence(key, {"fields": ["amount"], "adjacent": 1}, item).json()
            assert receipt["cny_check"]["status"] == "match"
            cross = next(h["price_band"] for h in receipt["hits"] if h.get("price_band"))
            assert cross["computed"] == "206350.00" and cross["status"] == "match"
            assert not receipt.get("cost_scope_hold")
            if change and n:
                with app.ctx.db.tenant_session(app.a.scope) as s:
                    source = s.get(CandidateRow, band["candidate_ids"][0])
                    source.data = {**source.data, "text": "changed"}
            response = api.decide(
                key, item, info.headers["ETag"], decision="accept", receipt_id=receipt["receipt_id"]
            )
            if change and n:
                assert response.status_code == 409, response.text
                assert api.item(key, item).json()["status"] == "awaiting_second_review"
            else:
                assert response.status_code == 201, response.text
                assert response.json()["status"] == ("resolved" if n else "awaiting_second_review")


@pytest.mark.integration
def test_valid_but_conflicting_crop_blocks_direct_accept(tmp_path, monkeypatch):
    from dataclasses import replace

    from omniocr.engines.ppv5 import MobileCPU

    real = MobileCPU.recognize_band

    def conflict(self, page, timeout_s):
        result = real(self, page, timeout_s)
        return replace(
            result,
            observations=[
                replace(o, text=o.text.replace("柒万陆仟", "捌万陆仟").replace("76,450", "86,450"))
                for o in result.observations
            ],
        )

    monkeypatch.setattr(MobileCPU, "recognize_band", conflict)
    lines = (
        "6.2 本合同价格为人民币（大写）柒万陆仟肆佰伍拾元整",
        "（￥76,450.00）（含税），本合同价格包括现场辅导费用。",
    )
    with (
        _gross_job(tmp_path, monkeypatch, aligned=True, printed_rows=lines) as (app, job, _),
        TestClient(create_app(app.ctx), headers=_h(app.a.api_key)) as c,
    ):
        key = _principal(app, "difference-check", {"reviewer"})[1]
        api = Api(c, job.document_id)
        item = _item(app, job.job_id, "field:amount")
        info = api.item(key, item)
        receipt = api.evidence(key, {"fields": ["amount"]}, item).json()
        assert receipt["cny_check"]["computed"] == "76450.00"
        band = next(h["price_band"] for h in receipt["hits"] if h.get("price_band"))
        assert band["computed"] == "86450.00" and band["status"] == "match"
        assert receipt["cost_scope_hold"] is True
        response = api.decide(
            key, item, info.headers["ETag"], decision="accept", receipt_id=receipt["receipt_id"]
        )
        assert response.status_code == 422 and response.json()["code"] == "INVALID_DECISION"
