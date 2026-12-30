"""Malformed contract readings can only generate visual comparisons, never automatic edits."""

import pytest

from omniocr.repair.contract_format import alternate_format

BOX = (10, 10, 350, 50)


def compare(name, raw, reading, reason, box=BOX, label="合同编号：", **kw):
    f = {"name": name, "raw": raw, "reasons": [reason], **kw}
    return alternate_format(f, label + raw, label + reading, BOX, box)


@pytest.mark.parametrize("bad,good", [("AB 12", "AB-12"), ("AB.2", "AB-2"), ("AB口1", "AB01")])
def test_code_one_glyph_tied_to_original_box(bad, good):
    change = compare("contract_no", bad, good, "IDENTIFIER_FORMAT")
    assert change == {"index": 2, "original": bad, "reading": good, "value": good}


def test_invalid_leap_day_keeps_second_reading_separate_from_date_draft():
    change = compare("sign_date", "2025年2月29日", "2024年2月29日", "DATE_INVALID", label="签约日期：")
    assert change == {
        "original": "2025年2月29日",
        "reading": "2024年2月29日",
        "value": "2024-02-29",
        "index": 3,
    }


@pytest.mark.parametrize(
    "opts",
    [
        {"box": (50, 100, 390, 140)},
        {"label": "原合同编号："},
        {"label": "合同编号：："},
        {"alternatives": [{"atom_id": "b"}]},
        {"label": "附件编号："},
    ],
)
def test_unrelated_or_ambiguous_comparison_is_suppressed(opts):
    assert compare("contract_no", "AB.12", "AB-12", "CONSTRAINT_PATTERN", **opts) is None


@pytest.mark.parametrize("new", ["AB.12", "AX-12", "AB-123", "AB 12", "AB#12"])
def test_more_than_one_change_or_invalid_reading(new):
    assert compare("contract_no", "AB.12", new, "CONSTRAINT_PATTERN") is None
