"""FR-32.6 suite registry rules and paired table reporting."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from omniocr.evaluation.suites import EXTERNAL, SuiteError, SuiteSpec, bucket, paired_table, validate_suite

LOCAL = dict(
    commit="abc1234", data_license="omniocr-synthetic-generated", evaluator="x", evaluator_version="1"
)


def test_local_suites_must_be_pinned_and_licensed() -> None:
    assert validate_suite(SuiteSpec("s", "local_measured", "t", **LOCAL)).suite_id == "s"
    for k in LOCAL:
        with pytest.raises(SuiteError, match="unpinned"):
            validate_suite(SuiteSpec("s", "local_measured", "t", **(LOCAL | {k: None})))
    with pytest.raises(SuiteError, match="licence"):
        validate_suite(SuiteSpec("s", "local_measured", "t", **(LOCAL | {"data_license": "cc-by-nc"})))
    with pytest.raises(SuiteError, match="cited"):
        validate_suite(SuiteSpec("s", "self_reported", "t", **LOCAL))
    with pytest.raises(SuiteError, match="why"):
        validate_suite(SuiteSpec("s", "public_third_party", "t", status="reference_only"))
    assert all(validate_suite(s).status == "reference_only" and s.reason for s in EXTERNAL)


def test_table_scores_are_always_paired_with_coverage() -> None:
    r = paired_table([(True, 1.0), (True, 0.5), (False, None), (False, 0.9)])
    assert r == {
        "samples": 4,
        "detected": 2,
        "coverage": 0.5,
        "conditional_score": 0.75,
        "end_to_end_score": 0.375,
    }
    assert paired_table([])["coverage"] is None
    assert paired_table([(False, None)])["conditional_score"] is None


def test_buckets() -> None:
    b = bucket(rows=120, pages=6, seals=None, domain="invoice", language="zh+en")
    assert b == {
        "array_rows": ">50",
        "table": "continued",
        "seals": "unknown",
        "domain": "invoice",
        "language": "zh+en",
    }
    assert bucket(rows=10, pages=1, seals=True, domain="d", language="l")["array_rows"] == "<=10"


@pytest.mark.integration
def test_suite_eval_fixture_scope(tmp_path: Path) -> None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
    import suite_eval

    out = tmp_path / "s.json"
    assert suite_eval.main(["--per-bucket", "1", "--scopes", "fixture", "--out", str(out)]) == 0
    r = json.loads(out.read_text(encoding="utf-8"))
    buckets = r["longtable"]["fixture"]
    assert set(buckets) == {"rows <=10 / single_page", "rows 11-50 / continued", "rows >50 / continued"}
    for v in buckets.values():
        assert v["rows"]["matched"] == v["rows"]["truth_rows"] and v["rows"]["critical_auto_accepted"] == 0
        assert set(v["table_score"]) >= {"coverage", "conditional_score", "end_to_end_score"}
    assert r["crop"]["targets"] == 0  # E09 not requested
    assert {s["status"] for s in r["suites"] if s["source_kind"] != "local_measured"} == {"reference_only"}
