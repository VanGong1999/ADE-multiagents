"""A field link must not resolve a similarly named target or another document."""

import pytest
from fastapi.testclient import TestClient
from tests.conftest import App
from tests.integration.test_review_handoff import _h, _item, _principal, _run

from omniocr.api.app import create_app

pytestmark = pytest.mark.integration


def test_review_target_bound_to_revision_job_and_workspace(app: App) -> None:
    job, _ = _run(app, seed=7901)
    other, _ = _run(app, seed=7902)
    _, key = _principal(app, "r79", {"reviewer"})
    url = "/api/v1/reviews"
    query = dict(job_id=job, revision="1", field_path="invoice_no", status="all")
    with TestClient(create_app(app.ctx)) as client:
        for job_id in (job, other):
            response = client.get(url, params={**query, "job_id": job_id}, headers=_h(key))
            assert response.status_code == 200
            assert [row["id"] for row in response.json()["reviews"]] == [
                _item(app, job_id, "field:invoice_no")
            ]
        for patch in (
            {"field_path": "invoice%no"},
            {"field_path": "invoice__o"},
            {"field_path": "field:invoice_no"},
            {"revision": "2"},
        ):
            response = client.get(url, params={**query, **patch}, headers=_h(key))
            assert response.json() == {"next_cursor": None, "reviews": []}
        assert client.get(url, params=query, headers=_h(app.b.api_key)).json()["reviews"] == []
        for missing in ("revision", "job_id"):
            assert (
                client.get(
                    url, params={k: v for k, v in query.items() if k != missing}, headers=_h(key)
                ).status_code
                == 422
            )


@pytest.mark.parametrize(
    ("continuation", "status"),
    [
        ("（30,001.00）（含税）", "match"),
        ("（￥30,009.00）（含税）", "mismatch"),
        ("另一合同总额（30,001.00）（含税）", None),
        ("保证金（30,001.00）（含税）", None),
        ("（30,001.00）（未税）", None),
    ],
)
def test_review_fetches_exact_price_continuation(tmp_path, monkeypatch, continuation, status):
    from tests.integration.test_glm_price_region import Api, band_job

    title = "7.4 本合同含税总金额为人民币（大写）叁万零壹元整"
    app, job, _, calls = band_job(
        tmp_path,
        monkeypatch,
        first_line=title.replace("叁", "参"),
        second_line=continuation,
        response=title + "（￥30,001.00）（含税）",
    )
    try:
        assert len(calls) == 1
        _, key = _principal(app, "reader79", {"reviewer"})
        item = _item(app, job.job_id, "field:amount")
        with TestClient(create_app(app.ctx)) as http:
            api = Api(http, job.document_id)
            detail = api.item(key, item).json()
            assert detail["source_field"]["normalized"] is None
            assert "NUMBER_UNPARSEABLE" in detail["reason_codes"]
            query = {"fields": ["amount"]}
            payload = api.evidence(key, query, item).json()
            hits = payload["hits"]
            (band,) = [h["price_band"] for h in hits if "price_band" in h]
            assert band["status"] == "match"
            if status:
                (extra,) = [h for h in hits if h["text"] == continuation]
                assert band["first_read"]["atom_id"] == extra["atom_id"]
                assert band["first_read"]["status"] == status
            else:
                assert "first_read" not in band
                assert all(h["text"] != continuation for h in hits)
            assert "price_band" not in api.evidence(key, query).text
    finally:
        app.ctx.db.dispose()


def test_unreadable_glm_strip_has_image_only_and_no_amount(tmp_path, monkeypatch):
    from tests.integration.test_glm_price_region import Api, band_job

    app, job, _, calls = band_job(tmp_path, monkeypatch, response="支付总额为人民币（大写）____，税额另列。")
    try:
        assert len(calls) == 1
        _, key = _principal(app, "image-reader", {"reviewer"})
        item = _item(app, job.job_id, "field:amount")
        with TestClient(create_app(app.ctx)) as http:
            api = Api(http, job.document_id)
            detail = api.item(key, item).json()
            assert detail["missing_source"] and detail["source_field"]["normalized"] is None
            clue = detail["page_clues"][0]
            assert clue["price_band"]
            query = {"atoms": [clue["context_atom"]], "pages": [0], "adjacent": 2}
            payload = api.evidence(key, query, item).json()
            band = payload["hits"][0]["price_band"]
            assert set(band) == {"status", "engine", "region"}
            assert band["status"] == "region_only"
            assert band["engine"] == "E02" and len(band["region"]) == 4
            assert "price_band" not in api.evidence(key, query).text
    finally:
        app.ctx.db.dispose()
