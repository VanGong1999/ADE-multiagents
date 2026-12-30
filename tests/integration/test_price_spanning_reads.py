"""A gross amount split across two Tesseract lines can be compared, never filled in."""

import pytest
from fastapi.testclient import TestClient
from tests.integration.test_glm_price_region import Api, _item, _principal, band_job

from omniocr.api.app import create_app
from omniocr.repair.price_band import reading_digest
from omniocr.review.clues import compare_price_line

pytestmark = pytest.mark.integration
LABEL = "4.2 本合同含税总金额为人民币（大写）"
REGIONAL = LABEL + "叁万零壹元整（￥30,001.00）（含税）"
FIRST = LABEL + "参万零壹元整（￥30，"
LAST = "001.00）（含税），其中，不含税价格为人民币"


@pytest.mark.parametrize(
    ("first", "last", "sequence"),
    [
        (FIRST, LAST, "same"),
        (FIRST, LAST.replace("001", "007"), "different"),
        (FIRST.replace("￥", "羊"), LAST, "same"),
        (LABEL + "参万零壹元", "正（羊30,001.00）（含税），其中，不含税价格为人民币", "same"),
        (FIRST, LAST.replace("001", "01"), None),
        (FIRST, LAST.replace("含税）", "不含税）"), None),
        (FIRST.replace("￥", "负"), LAST, None),
    ],
)
def test_reviewer_reads_both_lines(tmp_path, monkeypatch, first, last, sequence):
    app, job, _, calls = band_job(
        tmp_path, monkeypatch, first_line=first, second_line=last, response=REGIONAL
    )
    try:
        assert len(calls) == 1
        _, key = _principal(app, "r83", {"reviewer"})
        item = _item(app, job.job_id, "field:amount")
        with TestClient(create_app(app.ctx)) as http:
            api = Api(http, job.document_id)
            detail = api.item(key, item).json()
            assert detail["source_field"]["normalized"] is None
            query = {"fields": ["amount"]}
            if detail["missing_source"]:
                anchor = detail["page_clues"][0]["context_atom"]
                query = {"atoms": [anchor], "pages": [0], "adjacent": 2}
            hits = api.evidence(key, query, item).json()["hits"]
            (band,) = [h["price_band"] for h in hits if "price_band" in h]
            assert band["role"] == "gross"
            if sequence is None:
                assert "first_read" not in band
                return
            reading = band["first_read"]
            lines = {h["atom_id"]: h["text"] for h in hits}
            assert lines[reading["start_atom"]] == first and lines[reading["atom_id"]] == last
            assert reading["status"] == "unclear" and reading["sequence_status"] == sequence
            assert reading.get("uncertain_marker") == ("羊" if "羊" in first + last else None)
            assert not any("price_hint" in h for h in hits)
            if reading["digit_layout"] == "wrapped":
                left, right = reading["digits"].split("\n")
                assert first.endswith(left) and last.startswith(right)
    finally:
        app.ctx.db.dispose()


@pytest.mark.parametrize(
    "broken",
    [
        "page",
        "parent",
        "outside",
        "missing",
        "text",
        "candidate",
        "engine",
        "order",
        "gap",
        "digest",
        "legacy",
    ],
)
def test_no_incomplete_comparison(broken):
    atoms = [
        dict(
            page_index=0,
            atom_id=str(i),
            parent_id="p",
            text=t,
            reading_order=i,
            kind="line",
            localization="native",
            candidate_ids=[str(i)],
            polygon=[[0, 25 * i], [100, 25 * i], [100, 25 * i + 20], [0, 25 * i + 20]],
        )
        for i, t in enumerate((FIRST, LAST))
    ]
    hits = [a.copy() for a in atoms]
    candidates = [
        dict(candidate_id=str(i), page_index=0, engine_id="E09", text=t, granularity="line")
        for i, t in enumerate((FIRST, LAST))
    ]
    doc = {"pages": [{"page_index": 0, "atoms": atoms}], "candidates": candidates}
    region = {"roi": [0, 0, 110, 200], "page_index": 0, "atom_id": "0", "digest": reading_digest([REGIONAL])}
    if broken == "page":
        hits[1]["page_index"] = 1
    if broken == "parent":
        atoms[1]["parent_id"] = "q"
    if broken == "outside":
        region["roi"][3] = 42
    if broken == "missing":
        hits.pop()
    if broken == "text":
        hits[0]["text"] = "hidden"
    if broken == "candidate":
        candidates[1]["text"] = "alternate"
    if broken == "engine":
        candidates[0]["engine_id"] = "E02"
    if broken == "order":
        atoms[1]["reading_order"] = -1
    if broken == "gap":
        for point in atoms[1]["polygon"]:
            point[1] += 100
    if broken == "digest":
        region["digest"] = reading_digest([REGIONAL], previous=True)
    assert not compare_price_line(doc, hits, region, "30,001.00", [REGIONAL], legacy=broken == "legacy")
