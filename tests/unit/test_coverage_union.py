"""Independent ink coverage must not count repeated OCR area or hide missing glyph runs."""

import pytest
from hypothesis import given
from hypothesis import strategies as st

from omniocr.fusion.coverage import coverage_report, covered_fraction, end_residuals
from omniocr.repair.accept import NewLine, accept_missing_region


def test_duplicate_selected_boxes_do_not_count_as_additional_coverage() -> None:
    ink = (0.0, 0.0, 100.0, 10.0)
    selected = [(0.0, 0.0, 30.0, 10.0)] * 2
    assert covered_fraction(ink, selected) == pytest.approx(0.3)
    report = coverage_report(selected, {"ink": [ink]})
    assert report.sources[0].covered == 0
    assert report.gap_regions == [ink]


def test_partially_overlapping_selected_boxes_use_two_dimensional_union() -> None:
    ink = (0.0, 0.0, 100.0, 10.0)
    selected = [(0.0, 0.0, 60.0, 6.0), (0.0, 4.0, 60.0, 10.0)]
    assert covered_fraction(ink, selected) == pytest.approx(0.6)


@pytest.mark.parametrize(
    ("ink", "selected", "missing"),
    [
        (
            (0.0, 0.0, 100.0, 10.0),
            [(0.0, 0.0, 40.0, 10.0), (60.0, 0.0, 100.0, 10.0)],
            (40.0, 0.0, 60.0, 10.0),
        ),
        (
            (0.0, 0.0, 10.0, 100.0),
            [(0.0, 0.0, 10.0, 40.0), (0.0, 60.0, 10.0, 100.0)],
            (0.0, 40.0, 10.0, 60.0),
        ),
    ],
)
def test_missing_internal_glyph_run_is_a_gap(ink, selected, missing) -> None:  # type: ignore[no-untyped-def]
    report = coverage_report(selected, {"ink": [ink]})
    assert report.status == "gaps"
    assert report.gap_regions == [missing]


def test_vertical_missing_end_is_a_gap_but_adjacent_column_is_not_coverage() -> None:
    ink = (0.0, 0.0, 10.0, 100.0)
    assert end_residuals(ink, [(0.0, 20.0, 10.0, 100.0)]) == [(0.0, 0.0, 10.0, 20.0)]
    assert end_residuals(ink, [(20.0, 0.0, 30.0, 100.0)]) == []


def test_tiny_segmentation_slack_is_not_a_missing_glyph() -> None:
    ink = (0.0, 0.0, 100.0, 10.0)
    selected = [(0.0, 0.0, 49.0, 10.0), (51.0, 0.0, 100.0, 10.0)]
    assert coverage_report(selected, {"ink": [ink]}).status == "complete"


def test_duplicate_partial_repair_results_do_not_close_a_missing_region() -> None:
    gap = (0.0, 0.0, 100.0, 10.0)
    lines = [NewLine(str(i), "partial", (0.0, 0.0, 30.0, 10.0), "same") for i in range(2)]
    verdict = accept_missing_region(gap, gap, lines)
    assert not verdict.accepted and verdict.reason == "no_improvement"
    assert verdict.evidence_change["covered_after"] == pytest.approx(0.3)


@given(st.lists(st.tuples(*(st.integers(-2, 12) for _ in range(4))), max_size=15))
def test_union_matches_an_independent_integer_pixel_oracle(rectangles) -> None:  # type: ignore[no-untyped-def]
    selected = [(min(a, c), min(b, d), max(a, c), max(b, d)) for a, b, c, d in rectangles]
    pixels = {
        (x, y)
        for x in range(10)
        for y in range(10)
        if any(x0 <= x < x1 and y0 <= y < y1 for x0, y0, x1, y1 in selected)
    }
    assert covered_fraction((0.0, 0.0, 10.0, 10.0), selected) == pytest.approx(len(pixels) / 100)
