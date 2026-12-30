"""A quantity receipt can expand to two local lines, never to neighbours or an entire OCR row."""

from typing import Any

import pytest

from omniocr.review.handoff import _quantity_lines
from omniocr.storage.models import ReviewItem


@pytest.mark.parametrize("problem", ["none", "foreign", "missing_box", "third", "missing_source", "changed"])
def test_quantity_readings_require_two_grounded_sources_in_one_cell(problem: str) -> None:
    item = ReviewItem(
        target="field:line_items[0].quantity", atom_id="w", reason_codes=["INVOICE_QUANTITY_OVERLAP"]
    )
    line: dict[str, Any] = dict(
        atom_id="part",
        parent_id="cell",
        kind="line",
        attributes={"split_by": "word_boxes"},
        text="1",
        polygon=[[5, 2], [9, 2], [9, 12], [5, 12]],
        localization="native",
        candidate_ids=["row"],
    )
    sibling = dict(line, atom_id="whole", text="1d)", attributes={}, candidate_ids=["local"])
    atoms = [
        dict(atom_id="w", kind="word", parent_id="part", text="1"),
        dict(atom_id="cell", kind="cell", attributes={"measured_integer": "1"}),
        line,
        sibling,
        dict(line, atom_id="neighbour", parent_id="other"),
    ]
    candidates = [
        dict(candidate_id="local", engine_id="E04", page_index=0, granularity="line", text="1d)"),
        dict(candidate_id="row", engine_id="E09", page_index=0, granularity="line", text="Product 1 250"),
    ]
    if problem == "foreign":
        sibling["parent_id"] = "other"
    if problem == "missing_box":
        sibling["polygon"] = None
    if problem == "third":
        atoms.append(dict(sibling, atom_id="extra"))
    if problem == "missing_source":
        candidates.pop()
    if problem == "changed":
        line["text"] = "2"
    bundle = {"document": {"pages": [{"page_index": 0, "atoms": atoms}], "candidates": candidates}}
    assert _quantity_lines(item, bundle) == ({"part": "E09", "whole": "E04"} if problem == "none" else {})
