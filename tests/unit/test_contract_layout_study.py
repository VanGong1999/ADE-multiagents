"""Reconcile archived synthetic field results without joining on the extracted value."""

import json
from collections import Counter
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2] / "docs/audit/evidence/phase-55"
FIELDS = {"contract_no", "amount", "sign_date", "party_a", "party_b", "signer"}


@pytest.mark.parametrize(
    ("before", "after", "size", "old", "new", "empty"),
    [("before", "after", 8, 30, 39, 9), ("confirmation-off", "confirmation-on", 12, 39, 60, 12)],
)
def test_layout_study_pairs(before, after, size, old, new, empty):
    left, right = (json.loads((ROOT / f"{key}.json").read_bytes()) for key in (before, after))
    assert left["group"] == right["group"] and left["engine"] == right["engine"]
    if size == 12:
        assert left["options"] | {"scan_recovery": True} == right["options"]
        assert not left["options"]["scan_recovery"] and left["rules"] == right["rules"]
    else:
        assert left["options"] == right["options"] and left["rules"] != right["rules"]

    def index(report):
        rows = report["rows"]
        assert Counter(r["verdict"] for r in rows) == report["counts"]
        assert len(rows) == size * len(FIELDS)
        assert len({r["sha256"] for r in rows}) == size
        assert {r["field"] for r in rows} == FIELDS
        assert len({r["case"] for r in rows}) == size
        assert len({(r["case"], r["field"]) for r in rows}) == len(rows)
        for r in rows:
            if r["verdict"] == "exact":
                assert r["observed"] == r["expected"] and r["expected"] is not None
                assert r["located"] and r["verified_pages"] == [1] and "FIELD_CONFLICT" not in r["reasons"]
            if r["verdict"] == "abstain":
                assert r["observed"] is r["expected"] is None and not r["located"] and not r["verified_pages"]
        return {(r["sha256"], r["case"], r["field"], r["expected"]): r["verdict"] for r in rows}

    a, b = index(left), index(right)
    assert a.keys() == b.keys()
    assert Counter(a.values())["exact"] == old
    assert Counter(b.values()) == {"exact": new, "abstain": empty}
    assert sum(a[k] != "exact" and b[k] == "exact" for k in b) == new - old
    if size == 12:
        assert {
            (k, sum(v == "exact" for (_, case, _, _), v in a.items() if case.endswith(k)))
            for k in ("clean", "motion", "stamp", "tilt")
        } == {("clean", 15), ("motion", 0), ("stamp", 11), ("tilt", 13)}
