"""An evidence group may compact only fully observed rows with one shared candidate."""

import pytest

from omniocr.review.handoff import _source_receipt, handle
from omniocr.review.source_rows import source_rows

pytestmark = pytest.mark.unit


def receipt():
    atoms = [
        dict(
            atom_id="t",
            kind="table",
            page_index=0,
            attributes=dict(source="cv_ruled_tables", rows=4, cols=4, irregular=False),
        )
    ]
    candidates = [
        dict(candidate_id="s", page_index=0, engine_id="E09", granularity="line", text="1耗材80.00")
    ]
    hits = []
    for i, value in enumerate(["1", "耗材", "80.00"]):
        aid = f"l{i}"
        atoms.append(
            dict(
                atom_id=f"c{i}",
                kind="cell",
                parent_id="t",
                page_index=0,
                attributes=dict(row=2, col=i, col_span=1, row_span=1, content="text"),
            )
        )
        a = dict(
            atom_id=aid,
            kind="line",
            parent_id=f"c{i}",
            page_index=0,
            text=value,
            candidate_ids=["s", aid],
            polygon=[[1, 1], [2, 1], [2, 2], [1, 2]],
        )
        atoms.append(a)
        candidates.append(
            dict(candidate_id=aid, page_index=0, engine_id="E10", granularity="line", text=value)
        )
        hits.append(dict(a, review_required=True, handle=handle("d", 1, aid)))
    doc = dict(pages=[dict(atoms=atoms, page_index=0)], document_id="d", revision=1, candidates=candidates)
    _, readings = _source_receipt(doc, [h["handle"] for h in hits], {h["atom_id"] for h in hits}, "r")
    for h in hits:
        h["readings"] = readings[h["handle"]]
    return doc, hits


def test_only_emits_existing_identifier_and_position_in_physical_order():
    doc, hits = receipt()
    assert source_rows(doc, hits[::-1]) == [
        {"row_index": 2, "members": [{"atom_id": f"l{i}", "column_index": i} for i in range(3)]}
    ]


@pytest.mark.parametrize(
    "case",
    [
        "partial",
        "adjacent",
        "masked",
        "spanning",
        "collision",
        "other_row",
        "wrong_page",
        "other_id",
        "unlocalized",
        "irregular",
        "duplicate",
        "repeated",
    ],
)
def test_no_group_on_uncertain_ownership(case):
    doc, hits = receipt()
    table, cell, line = doc["pages"][0]["atoms"][:3]
    if case == "partial":
        hits.pop()
    elif case == "adjacent":
        hits[0]["review_required"] = False
    elif case == "masked":
        hits[0]["readings"][0]["text"] = "***"
    elif case == "spanning":
        cell["attributes"]["col_span"] = 2
    elif case == "collision":
        cell["attributes"]["col"] = 1
    elif case == "other_row":
        cell["attributes"]["row"] = 3
    elif case == "wrong_page":
        doc["candidates"][0]["page_index"] = 1
    elif case == "other_id":
        doc["candidates"].append(dict(doc["candidates"][0], candidate_id="alias"))
        for a in doc["pages"][0]["atoms"][4::2]:
            a["candidate_ids"] = ["alias", a["atom_id"]]
        hits[1]["readings"][0]["scope"] = "multiple_regions"
        hits[2]["review_required"] = False
    elif case == "unlocalized":
        line["polygon"] = None
    elif case == "irregular":
        table["attributes"]["irregular"] = True
    elif case == "duplicate":
        hits.append(hits[1])
    elif case == "repeated":
        doc["candidates"].append(doc["candidates"][0])
    assert not source_rows(doc, hits)
