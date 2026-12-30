"""Two local OCR readings can agree on digits while the symbol or section remains unclear."""

import pytest
from fastapi.testclient import TestClient
from tests.integration.test_glm_price_region import Api, _item, _principal, band_job

from omniocr.api.app import create_app
from omniocr.review.clues import split_price

pytestmark = pytest.mark.integration


@pytest.mark.parametrize(
    ("section", "ending", "expected"),
    [
        ("4.2", "元整_〉（Y30,001.00）（含税）", "match"),
        ("4.2", "元整_〉（Y30,002.00）（含税）", "mismatch"),
        ("4.□", "（￥30,001.00）（含税）", "match"),
        ("3.?", "（￥30,001.00）（含税）", None),
        ("4.2", "元整（USD30,001.00）（含税）", None),
        ("4.2", "（Y30,001.00万元）（含税）", None),
        ("4.2", "首付款（Y30,001.00）（含税）", None),
    ],
)
def test_compare_review_only(tmp_path, monkeypatch, section, ending, expected):
    verify_marker(tmp_path, monkeypatch, section, ending, expected)


@pytest.mark.parametrize("digit,expected", [("1", "match"), ("2", "mismatch")])
def test_replay_wrapped_against_damaged_symbol(tmp_path, monkeypatch, digit, expected):
    verify_marker(tmp_path, monkeypatch, "4.2", f"元整（Y30,00{digit}.00）（含税）", expected, wrapped=True)


def verify_marker(tmp_path, monkeypatch, section, ending, expected, *, wrapped=False):
    title = "本合同含税总金额为人民币（大写）"
    digits = "￥30，\n001.00" if wrapped else "30,001.00元"
    app, job, _, calls = band_job(
        tmp_path,
        monkeypatch,
        first_line=section + " " + title + "参万零壹",
        second_line=ending,
        response="4.2 " + title + f"叁万零壹元整（{digits}）（含税）",
    )
    try:
        assert len(calls) == 1
        _, key = _principal(app, "r80", {"reviewer"})
        item = _item(app, job.job_id, "field:amount")
        with TestClient(create_app(app.ctx)) as http:
            api = Api(http, job.document_id)
            detail = api.item(key, item).json()
            assert detail["source_field"]["normalized"] is None
            query = {"fields": ["amount"]}
            if detail["missing_source"]:
                clue = detail["page_clues"][0]
                query = {"atoms": [clue["context_atom"]], "pages": [0], "adjacent": 2}
            receipt = api.evidence(key, query, item).json()
            (band,) = [h["price_band"] for h in receipt["hits"] if h.get("price_band")]
            assert band["status"] == "match" and band["role"] == "gross"
            if wrapped:
                assert band["digit_layout"] == "wrapped" and band["digits"] == digits[1:]
            if expected:
                first = band["first_read"]
                assert first["status"] == expected
                assert first.get("uncertain_marker") == ("Y" if "Y" in ending else None)
                assert first.get("section_status") == ("unclear" if "□" in section else None)
                (observed,) = [h for h in receipt["hits"] if h["atom_id"] == first["atom_id"]]
                assert first["digits"] in observed["text"] and "price_hint" not in observed
            else:
                assert "first_read" not in band
            if "Y" in ending:
                assert split_price(title, ending) is None
    finally:
        app.ctx.db.dispose()


def test_price_trace_projects_only_pages_and_known_exit(tmp_path, monkeypatch):
    from omniocr.observability.trace import build_trace
    from omniocr.storage.models import Job, WorkItem

    title = "本合同价格（服务费）为人民币（大写）"
    app, job, _, calls = band_job(
        tmp_path, monkeypatch, first_line=title + "贰万", response=title + "贰万元整（￥20,000.00）（含税）"
    )
    try:
        assert len(calls) == 1
        with app.ctx.db.tenant_session(app.a.scope) as session:
            task = session.get(Job, job.job_id)

            def summary():
                return next(
                    n["quality_summary"]
                    for n in build_trace(session, task, "summary")["nodes"]
                    if n["stage"] == "repair"
                )

            item = session.query(WorkItem).filter_by(job_id=job.job_id, stage="repair").one()
            out = summary()
            counters = {"diagnoses", "attempts", "accepted", "gap_coverage"}
            assert set(out) == counters | {"exit_reason", "price_pages"}
            assert set(out["gap_coverage"]) == {"pages"}
            for page in out["gap_coverage"]["pages"]:
                assert set(page) == {
                    "page_index",
                    "total",
                    "tried",
                    "recovered",
                    "retried",
                    "recovered_on_retry",
                }
                assert all(type(count) is int for count in page.values())
            assert out["exit_reason"] == item.result["exit_reason"] and out["price_pages"] == [0]
            item.result = {**item.result, "exit_reason": "private", "price_bands": [{"page_index": 999}]}
            assert summary() == {key: out[key] for key in counters}
            session.rollback()
    finally:
        app.ctx.db.dispose()


@pytest.mark.parametrize("raw,sequence", [("30.001.00", "same"), ("30．002．00", "different")])
def test_double_decimal_is_not_a_price_or_a_vote(tmp_path, monkeypatch, raw, sequence):
    from tests.integration.test_fr02_inputs import _result

    from omniocr.repair.price_band import reading_digest
    from omniocr.review.clues import compare_price_line

    title = "4.1 本合同价格为人民币（大写）"
    lines = [title + "叁万零壹元整（￥30,001.00）（含税）"]
    app, job, _, calls = band_job(
        tmp_path,
        monkeypatch,
        first_line=title + "参万零壹元整",
        second_line=raw + "）（含税）",
        response=lines[0],
    )
    try:
        assert len(calls) == 1
        _, key = _principal(app, "double", {"reviewer"})
        item = _item(app, job.job_id, "field:amount")
        with TestClient(create_app(app.ctx)) as http:
            api = Api(http, job.document_id)
            detail = api.item(key, item).json()
            assert detail["source_field"]["normalized"] is None
            query = {"fields": ["amount"]}
            if detail["missing_source"]:
                clue = detail["page_clues"][0]
                query = {"atoms": [clue["context_atom"]], "pages": [0], "adjacent": 2}
            hits = api.evidence(key, query, item).json()["hits"]
            (first,) = [h["price_band"]["first_read"] for h in hits if h.get("price_band")]
            assert (
                first["digits"] == raw
                and first["status"] == "unclear"
                and first["sequence_status"] == sequence
            )
            assert all("price_hint" not in h for h in hits)
            from sqlalchemy import select

            from omniocr.storage.models import RevisionRow

            with app.ctx.db.tenant_session(app.a.scope) as s:
                doc = s.scalar(select(RevisionRow).filter_by(job_id=job.job_id)).ir["document"]
            region = _result(app, job.job_id, "repair")["price_bands"][0]
            for digest in (reading_digest(lines, previous=True), reading_digest(lines, legacy=True)):
                assert compare_price_line(doc, hits, {**region, "digest": digest}, "30,001.00", lines) is None
    finally:
        app.ctx.db.dispose()


@pytest.mark.parametrize(
    "raw,status",
    [
        ("￥30001", "match"),
        ("30,001元", "match"),
        ("￥30002", "mismatch"),
        ("30001", None),
        ("30001万元", None),
        ("￥30.001", None),
    ],
)
def test_integral_gross_requires_currency_and_role(tmp_path, monkeypatch, raw, status):
    title = "4.1 本合同价格为人民币（大写）"
    app, job, _, calls = band_job(
        tmp_path,
        monkeypatch,
        first_line=title + "参万零壹元整",
        second_line=f"（{raw}）（含税）",
        response=title + "叁万零壹元整（￥30001）（含税）",
    )
    try:
        assert len(calls) == 1
        _, key = _principal(app, "whole", {"reviewer"})
        item = _item(app, job.job_id, "field:amount")
        with TestClient(create_app(app.ctx)) as http:
            api = Api(http, job.document_id)
            detail = api.item(key, item).json()
            assert detail["source_field"]["normalized"] is None
            query = {"fields": ["amount"]}
            if detail["missing_source"]:
                clue = detail["page_clues"][0]
                query = {"atoms": [clue["context_atom"]], "pages": [0], "adjacent": 2}
            hits = api.evidence(key, query, item).json()["hits"]
            (band,) = [h["price_band"] for h in hits if h.get("price_band")]
            assert band["status"] == "match" and band.get("first_read", {}).get("status") == status
            assert all("price_hint" not in h for h in hits)
    finally:
        app.ctx.db.dispose()
