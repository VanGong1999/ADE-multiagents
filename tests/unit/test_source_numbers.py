"""Numeric cues in an OCR review are relative to a specific source, never synthesized."""

import pytest

from omniocr.domain.source_readings import number_differences

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "a,b", [("001", "1"), ("10.00", "1000"), ("3%", "3"), ("-6", "+6"), ("8,000", "8000"), ("17.5", "17,5")]
)
def test_preserve_signs_decimals_leading_zeros_and_units(a, b):
    left, right = "📑合计 " + a + " 其他 5", "总计 " + b + " 其他 5"
    changed = number_differences([("E04", left), ("E09", right)])
    for key, line, value in [("E04", left, a), ("E09", right, b)]:
        (span,) = changed[key]
        assert line[slice(*span)] == value


def test_do_not_infer_matching_positions_for_missing_digits_or_split_lines():
    assert number_differences([("A", "甲"), ("B", "甲234")]) == {"A": [], "B": [(1, 4)]}
    assert number_differences([("A", "3 4"), ("B", "4")]) == {"A": [(0, 1), (2, 3)], "B": [(0, 1)]}
    assert not number_differences([("A", "7"), ("A", "8"), ("B", "78")])
    assert not number_differences([("A", "数量－ １２．３％"), ("B", "税率−12.3 %")])
    assert not number_differences([("A", "7")])
    assert not number_differences([("A", "A"), ("B", "B")])
    assert not number_differences([("A", "7 " * 257), ("B", "8")])
