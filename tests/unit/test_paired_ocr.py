import json
from pathlib import Path

from omniocr.evaluation.paired import grade, summarize


def test_numeric_repeats_signs_dates_precision_and_full_width():
    r = grade("−１，２３４.５０ 001 001 2025-12-04", "-1234.50 001 1 2025-12-04")
    assert r["missing"] == ["001"] and r["extra"] == ["1"]
    assert r["numeric"]["tp"] == 5
    assert grade("1.50", "1.5")["numeric"]["f1"] == 0
    assert grade("", "a")["cer"] is None


def test_micro_without_cross_page_credit():
    rows = [
        grade("123", "456") | {"status": "ok", "ms": 12},
        grade("456", "123") | {"status": "ok", "ms": 55},
        {"status": "timeout"},
        {"status": "failed"},
    ]
    s = summarize(rows)
    assert s["numeric"]["tp"] == 0 and s["failed"] == 2 and s["timeouts"] == 1
    assert (s["p50"], s["p95"]) == (12, 55)
    assert summarize([])["cer"] is None


def test_bundled_data_reproduces_without_services():
    data = json.loads(Path("docs/audit/evidence/phase-38/paired.json").read_bytes())
    for eid in data["summary"]:
        rows = []
        for p in data["pages"]:
            row = p["runs"][eid]
            rows.append(row)
            for k, v in grade(p["reference"], row["text"]).items():
                assert row[k] == v
        assert summarize(rows) == data["summary"][eid]


def test_tiled_alignment_uses_coordinates_and_retains_disagreement():
    from omniocr.engines.base import RawObservation
    from omniocr.evaluation.tiles import Line, merge, project

    a = Line((1, 2, 101, 20), "123", 0)
    b = Line((1, 30, 101, 50), "123", 1)
    d = Line((1, 2, 101, 20), "124", 1)
    fragment = Line((60, 2, 101, 20), "23", 2, True)
    chosen, repeated, conflicts = merge([a, b, d, fragment])
    assert chosen == [a, b] and repeated == [fragment] and conflicts == [d]
    local = RawObservation("line", "A", [(5, 6), (35, 6), (35, 14), (5, 14)])
    assert project(local, (80, 90, 160, 190), (200, 200), 2) == Line((85, 96, 115, 104), "A", 2)


def test_measured_tiles_and_reference_have_identical_source():
    root = Path("docs/audit/evidence/phase-38")
    base, high, tiled = [
        json.loads((root / f"{n}.json").read_bytes()) for n in ("paired", "paired-300", "tiled")
    ]
    for a, b, c in zip(base["pages"], high["pages"], tiled["pages"], strict=True):
        assert a["source"] == b["source"] == c["source"]
        assert a["reference"] == b["reference"]
        assert grade(a["reference"], c["text"])["numeric"] == c["numeric"]
        assert len(c["regions"]) <= 12 and c["failed"] == 0
