"""Date authorization, ADE repair and visibility through the normal reviewer path."""

import pytest
from fastapi.testclient import TestClient
from tests.integration.test_fr02_inputs import _result
from tests.integration.test_glm_price_region import band_job
from tests.integration.test_review_handoff import Api, _item, _principal

from omniocr.api.app import create_app
from omniocr.storage.models import CandidateRow, EvidenceReceiptRow

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("line", ["签 订 日 期：年 月 日", "签订日期：2025年2月30日"])
def test_signed_date_review_only(tmp_path, monkeypatch, line):
    app, job, provider, calls = band_job(
        tmp_path, monkeypatch, line, "签订日期：2025年2月20日", date_bands=True, price_bands=False
    )
    try:
        report = _result(app, job.job_id, "repair")
        assert len(calls) == 1 and calls[0][1] == 400 and not provider.active(), report
        [band] = report["date_bands"]
        assert not report["price_bands"] and "2025-02-20" not in str(report)
        _, key = _principal(app, "date-scope", {"reviewer"})
        item = _item(app, job.job_id, "field:sign_date")
        with TestClient(create_app(app.ctx)) as http:
            api = Api(http, job.document_id)
            detail = api.item(key, item)
            assert api.item(app.b.api_key, item).status_code == 404
            assert "2025-02-20" not in detail.text
            if " " in line:
                assert detail.json()["missing_source"]
                clue = detail.json()["page_clues"][0]
                assert clue["date_band"]
                query = {"atoms": [clue["context_atom"]], "pages": [0], "adjacent": 2}
            else:
                assert "DATE_INVALID" in detail.json()["reason_codes"]
                query = {"fields": ["sign_date"]}
            assert "date_band" not in api.evidence(key, query).text
            receipt = api.evidence(key, query, item).json()
            read = receipt["hits"][0]["date_band"]
            assert read["normalized"] == "2025-02-20" and "comparison" not in read
            assert read["region"][2][1] - read["region"][0][1] == 400
            assert "date_band_digest" not in receipt["coverage"]
            with app.ctx.db.tenant_session(app.a.scope) as session:
                stored = session.get(EvidenceReceiptRow, receipt["receipt_id"])
                assert "date_band_digest" in stored.coverage
            with app.ctx.db.tenant_session(app.a.scope) as session:
                candidate = session.get(CandidateRow, band["candidate_ids"][0])
                assert candidate.data["repair_accepted"] is False
                candidate.data = {**candidate.data, "text": "签订日期：2025年2月21日"}
            assert "date_band" not in api.evidence(key, query, item).text
            decision = api.decide(
                key, item, detail.headers["ETag"], decision="reject", receipt_id=receipt["receipt_id"]
            )
            assert decision.status_code == 409 and "EVIDENCE_NOT_OBSERVED" in decision.text, decision.text
    finally:
        app.ctx.db.dispose()


@pytest.mark.parametrize(
    ("enabled", "line", "second", "expected"),
    [
        (False, "签署时间：年月日", None, None),
        (True, "签约日期：2026年7月2日", None, None),
        (True, "计划签约日期：年月日", None, None),
        (True, "签约日期：年月日", "合同总价：20,O00.00元", "price_bands"),
        (True, "签订日期：2026年8月", None, "date_bands"),
    ],
)
def test_grant_roles_and_budget(tmp_path, monkeypatch, enabled, line, second, expected):
    app, job, provider, calls = band_job(
        tmp_path,
        monkeypatch,
        line,
        "签约日期：2026年8月8日\n合同总价为人民币（大写）贰万元整（￥20,000.00）",
        second,
        date_bands=enabled,
    )
    try:
        report = _result(app, job.job_id, "repair")
        assert len(calls) == int(bool(expected)), report
        assert {k for k in ("price_bands", "date_bands") if report[k]} == ({expected} if expected else set())
    finally:
        app.ctx.db.dispose()


@pytest.mark.parametrize(
    ("response", "outcome"),
    [
        ("签约日期：2025年3月4日", "match"),
        ("签约日期：2025年3月7日", "mismatch"),
    ],
)
def test_conflicting_dates_stay_in_review(tmp_path, monkeypatch, response, outcome):
    from omniocr.observability.trace import _quality_summary
    from omniocr.storage.models import RevisionRow, WorkItem

    app, job, _, calls = band_job(
        tmp_path,
        monkeypatch,
        "签约日期：2025年3月4日",
        response,
        "签约日期：2025年3月5日",
        date_bands=True,
        price_bands=False,
    )
    try:
        assert len(calls) == 1
        _, key = _principal(app, "date-conflict", {"reviewer"})
        item = _item(app, job.job_id, "field:sign_date")
        with app.ctx.db.tenant_session(app.a.scope) as session:
            record = session.query(WorkItem).filter_by(job_id=job.job_id, stage="repair").one()
            summary = _quality_summary(record)
            assert summary["date_pages"] == [0] and "2025" not in str(summary)
        with TestClient(create_app(app.ctx)) as http:
            api = Api(http, job.document_id)
            detail = api.item(key, item)
            assert "FIELD_CONFLICT" in detail.json()["reason_codes"]
            q = {"fields": ["sign_date"]}
            receipt = api.evidence(key, q, item).json()
            assert len(receipt["hits"]) >= 2
            read = next(h["date_band"] for h in receipt["hits"] if h.get("date_band"))
            assert read["comparison"] == outcome
            if outcome == "mismatch":
                with app.ctx.db.tenant_session(app.a.scope) as session:
                    row = session.query(RevisionRow).filter_by(job_id=job.job_id).one()
                    repair = row.ir["repair"]
                    [region] = repair["date_bands"]
                    roi = region["roi"].copy()
                    roi[1] -= 1
                    row.ir = {**row.ir, "repair": {**repair, "date_bands": [{**region, "roi": roi}]}}
                assert all("date_band" not in h for h in api.evidence(key, q, item).json()["hits"])
            decision = api.decide(
                key, item, detail.headers["ETag"], decision="reject", receipt_id=receipt["receipt_id"]
            )
            assert decision.status_code == (409 if outcome == "mismatch" else 201), decision.text
    finally:
        app.ctx.db.dispose()


def test_memory_guard_successful_cpu_and_explicit_incomplete_ade(tmp_path, monkeypatch):
    from omniocr.observability.trace import _quality_summary
    from omniocr.storage.models import WorkItem

    app, job, provider, calls = band_job(
        tmp_path,
        monkeypatch,
        "本合同签 订 日 期：2026年2月31日",
        "签署日期：2026年2月21日",
        date_bands=True,
        price_bands=False,
        memory=False,
    )
    try:
        record = _result(app, job.job_id, "repair")
        assert not calls and not provider.ledger.exists()
        assert record["regional_stops"] == [{"page_index": 0, "role": "sign_date", "reason": "region_memory"}]
        assert not record["date_bands"]
        with app.ctx.db.tenant_session(app.a.scope) as session:
            repair = session.query(WorkItem).filter_by(job_id=job.job_id, stage="repair").one()
            summary = _quality_summary(repair)
            assert "date_pages" not in summary and summary["regional_stops"] == record["regional_stops"]
        assert _item(app, job.job_id, "field:sign_date")
    finally:
        app.ctx.db.dispose()
