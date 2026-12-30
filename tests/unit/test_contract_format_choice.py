"""Separate readability of a contract candidate from agreement over its value."""

import pytest
from tests.unit.test_contract_names import fields


@pytest.mark.parametrize(
    "key,label,bad,good,expected",
    [
        ("contract_no", "合同编号", "京A12", "AB-003", "AB-003"),
        ("contract_no", "合同编号", "X", "AB-003", "AB-003"),
        ("sign_date", "签约日期", "2025年2月29日", "2024年2月29日", "2024-02-29"),
        ("sign_date", "签约日期", "2025年2月", "2025年2月18日", "2025-02-18"),
    ],
)
def test_repeated_invalid_header_does_not_hide_valid_conflict(key, label, bad, good, expected):
    row = fields(*(label + "：" + s for s in [bad, bad, good]))[key]
    assert row["raw"] == good and row["normalized"] == expected
    assert row["disposition"] == "needs_review"
    assert {"FIELD_CONFLICT", "ALTERNATIVE_FORMAT"} <= set(row["reasons"])
    assert {item["raw"] for item in row["alternatives"]} == {bad}


def test_two_valid_contract_numbers_still_require_review():
    row = fields("合同编号：A-01", "合同编号：B-02")["contract_no"]
    assert "FIELD_CONFLICT" in row["reasons"] and "ALTERNATIVE_FORMAT" not in row["reasons"]
    assert row["disposition"] == "needs_review"


def test_repeated_footer_does_not_hide_later_conflicting_number():
    lines = ["合同编号：AB-01"] * 13 + ["合同编号：AB-02", "合同编号：京A"]
    row = fields(*lines)["contract_no"]
    assert row["normalized"] == "AB-01"
    assert row["disposition"] == "needs_review"
    assert "ALTERNATIVES_TRUNCATED" in row["reasons"]
    assert len(row["alternatives"]) == 10
    assert [a["raw"] for a in row["alternatives"][:2]] == ["AB-02", "京A"]
