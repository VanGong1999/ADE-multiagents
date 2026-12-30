"""FR-37.3 retrieval semantics on a hand-built three-page revision."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError
from tests.relations.helpers import HEADER, body, line, rev, table

from omniocr.agent_runtime.retrieve import EvidenceQuery, retrieve


def _bundle() -> dict[str, Any]:
    r = rev(
        [
            [line(0, 1, "合同编号：HT-001", 50, 50), line(0, 2, "甲方：某某有限公司", 50, 90)],
            [
                line(1, 1, "第一条 标的", 50, 50),
                *table(1, 0, 50, 100, [60, 200, 120, 120], HEADER + body(2, 3)),
            ],
            [line(2, 1, "第二条 价款", 50, 50), line(2, 2, "总价 103.00 元", 50, 90)],
        ]
    )
    fields = [
        {"name": "contract_no", "evidence": [{"atom_id": "p0-l1", "page_index": 0}]},
        {"name": "total", "evidence": [{"atom_id": "p2-l2", "page_index": 2}]},
    ]
    return {"document": r.model_dump(mode="json"), "fields": fields}


def _ids(r) -> list[str]:
    return [h.atom_id for h in r.hits]


def test_exact_lookups_are_ordered_with_handles_and_full_coverage() -> None:
    q = EvidenceQuery(atoms=["p2-l1"], fields=["contract_no"], required=["p0-l1"])
    r = retrieve(_bundle(), q)
    assert _ids(r) == ["p0-l1", "p2-l1"]
    assert r.hits[0].handle == "doc_rel@1#p0-l1" and r.hits[0].matched_by == ("field:contract_no", "required")
    assert r.coverage == {"required": ["p0-l1"], "found": ["p0-l1"], "missing": {}, "complete": True}
    assert not r.truncated and r.problems == [] and len(r.digest) == 64
    assert retrieve(_bundle(), q).digest == r.digest


def test_scope_bounds_every_lookup_and_reports_why() -> None:
    q = EvidenceQuery(atoms=["p0-l1", "p9-l1"], fields=["total", "nope"], text="条", required=["p2-l2", "zz"])
    r = retrieve(_bundle(), q, allowed_pages={0, 1})
    assert {h.page_index for h in r.hits} <= {0, 1}
    assert _ids(r) == ["p0-l1", "p1-l1"]
    assert r.pages == [0, 1]
    assert r.coverage["missing"] == {"p2-l2": "OUT_OF_SCOPE", "zz": "NOT_FOUND"}
    assert not r.coverage["complete"]
    assert set(r.problems) == {"UNKNOWN_ATOM:p9-l1", "UNKNOWN_FIELD:nope"}
    narrowed = retrieve(_bundle(), EvidenceQuery(atoms=["p0-l1"], pages=[1, 2]), allowed_pages={0, 1})
    assert narrowed.hits == [] and narrowed.pages == [1] and narrowed.problems == ["OUT_OF_SCOPE:p0-l1"]


def test_adjacency_crosses_into_neighbour_pages_only_when_in_scope() -> None:
    q = EvidenceQuery(atoms=["p0-l2"], adjacent=1)
    r = retrieve(_bundle(), q)
    assert [(h.page_index, h.matched_by) for h in r.hits] == [
        (0, ("adjacent",)),
        (0, ("atom",)),
        (1, ("adjacent",)),  # first line of the next page in reading order
    ]
    assert _ids(retrieve(_bundle(), q, allowed_pages={0})) == ["p0-l1", "p0-l2"]


def test_tables_and_limits_mark_truncation_explicitly() -> None:
    q = EvidenceQuery(tables=["p1-tbl0"], required=["p1-tbl0-r4c3"], limit=5)
    r = retrieve(_bundle(), q)
    assert len(r.hits) == 5 and r.truncated
    assert r.coverage["missing"] == {"p1-tbl0-r4c3": "TRUNCATED"}
    full = retrieve(_bundle(), EvidenceQuery(tables=["p1-tbl0"], limit=200))
    assert not full.truncated and "p1-tbl0-r4c3" in _ids(full)
    assert retrieve(_bundle(), EvidenceQuery(tables=["p0-l1"])).problems == ["UNKNOWN_TABLE:p0-l1"]


def test_requested_evidence_outranks_adjacent_context_under_a_limit() -> None:
    q = EvidenceQuery(atoms=["p2-l2"], text="第", adjacent=2, limit=1)
    assert _ids(retrieve(_bundle(), q)) == ["p2-l2"]


@pytest.mark.parametrize(
    "bad",
    [
        {"atoms": ["../etc/passwd"]},
        {"atoms": ["a b"]},
        {"text": ""},
        {"text": "x" * 101},
        {"limit": 0},
        {"limit": 201},
        {"adjacent": 4},
        {"pages": [-1]},
        {"atoms": ["a"] * 51},
        {"sql": "1=1"},
    ],
)
def test_query_shape_is_bounded(bad: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        EvidenceQuery.model_validate(bad)
