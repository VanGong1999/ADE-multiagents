"""FR-14.4: text↔box alignment — one-to-many, duplicate disambiguation, ambiguity preserved."""

from __future__ import annotations

import pytest

from omniocr.grounding.text_align import DetBox, align, norm


def box(i: int, text: str, y: float | None = None) -> DetBox:
    yy = 20.0 * i if y is None else y
    return DetBox(f"b{i}", [(0.0, yy), (100.0, yy), (100.0, yy + 15), (0.0, yy + 15)], text, i)


def test_markdown_segments_align_after_normalisation() -> None:
    boxes = [box(0, "Invoice No. 12345"), box(1, "Date: 2024-03-01"), box(2, "Total: 99.50")]
    res = align(["# Invoice No. 12345", "**Date:** 2024-03-01", "- Total: 99.50"], boxes)
    assert [r.status for r in res] == ["aligned"] * 3
    assert [r.box_ids for r in res] == [("b0",), ("b1",), ("b2",)]
    assert all(r.localization == "aligned" and r.polygon for r in res)


def test_one_segment_to_many_boxes() -> None:
    boxes = [box(0, "Shanghai Pudong New"), box(1, "Area Century Avenue 100"), box(2, "Phone 021-1234")]
    res = align(["Shanghai Pudong New Area Century Avenue 100", "Phone 021-1234"], boxes)
    assert res[0].status == "aligned" and res[0].box_ids == ("b0", "b1")
    assert res[0].polygon is not None and res[0].polygon[2][1] == 35.0  # union spans both lines
    assert res[1].box_ids == ("b2",)


def test_repeated_text_disambiguated_by_reading_order() -> None:
    boxes = [
        box(0, "Subtotal"),
        box(1, "100.00"),
        box(2, "Tax"),
        box(3, "13.00"),
        box(4, "Total"),
        box(5, "100.00"),
    ]
    res = align(["Subtotal", "100.00", "Tax", "13.00", "Total", "100.00"], boxes)
    assert [r.box_ids for r in res] == [(f"b{i}",) for i in range(6)]
    assert all(r.status == "aligned" for r in res)


def test_unconstrained_duplicate_stays_ambiguous() -> None:
    boxes = [box(0, "Signature"), box(1, "Approved"), box(2, "Signature")]
    res = align(["Signature"], boxes)
    assert res[0].status == "ambiguous" and res[0].polygon is None
    assert set(res[0].alternatives) == {("b0",), ("b2",)}
    assert res[0].localization == "unavailable"


def test_unmatched_segment_has_no_geometry() -> None:
    res = align(["completely different hallucinated sentence"], [box(0, "Invoice"), box(1, "Total")])
    assert res[0].status == "unmatched" and res[0].polygon is None and not res[0].box_ids


def test_bounded_input() -> None:
    with pytest.raises(ValueError, match="alignment_too_large"):
        align(["x"] * 600, [box(i, "x") for i in range(600)])
    assert len(norm("a" * 10_000)) <= 2000


def test_cjk_and_fullwidth_normalisation() -> None:
    res = align(["发票号码：ＮＯ１２３"], [box(0, "发票号码:NO123")])
    assert res[0].status == "aligned"
