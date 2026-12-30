"""Cross-engine date comparisons must not erase a printed role on a spatial tie."""

import pytest
from tests.unit.extraction_helpers import box
from tests.unit.test_contract_names import fields

from omniocr.fusion.align import Member, Region
from omniocr.fusion.arbitrate import arbitrate


@pytest.mark.parametrize("reverse", [True, False])
@pytest.mark.parametrize(
    "qualifier", ["原供货合同", "计划", "签署日期（甲方）", "乙方（签章）", "采购方：", "（受托方）"]
)
def test_preserve_qualified_day(qualifier, reverse):
    bare = "签署日期：2032年1月7日"
    if qualifier.startswith("签"):
        full = bare.replace("签署日期", qualifier)
    elif qualifier.startswith("（"):
        full = bare + qualifier
    else:
        full = qualifier + bare
    left, right = (full, bare) if reverse else (bare, full)
    a = Member("t", "E09", "tesseract", left, box(50, 230, 810, 278), 0)
    b = Member("m", "E10", "ppocrv5-mobile", right, box(45, 225, 832, 280), 1)
    decision = arbitrate(Region("line", [a, b], "spatial"), accept=lambda _: True)
    assert decision.text == full and decision.status == "needs_review"
    assert decision.support == 1 and decision.alternatives[0]["text"] == bare
    assert decision.chosen == (["t"] if reverse else ["m"])
    f = fields(decision.text)["sign_date"]
    if qualifier in {"原供货合同", "计划"}:
        assert not f["normalized"]
    else:
        assert f["normalized"] == "2032-01-07" and "DATE_SIGNATORY_ONLY" in f["reasons"]


@pytest.mark.parametrize(
    "case", ["numeric", "offset", "lineage", "unboxed", "text_only", "unknown", "native"]
)
def test_no_role_transfer_between_unrelated_lines(case):
    bare = "签署时间：2036-08-15"
    longer = ("X" if case == "unknown" else "供应方") + bare
    if case == "numeric":
        longer = longer[:-1] + "8"
    a = Member("t", "E09", "tesseract", bare, box(42, 430, 810, 470), 0)
    b = Member(
        "m",
        "E10",
        "tesseract" if case == "lineage" else "ppocrv5-mobile",
        longer,
        None if case == "unboxed" else box(45, 135, 815, 180) if case == "offset" else box(45, 430, 820, 474),
        1,
    )
    result = arbitrate(
        Region("d", [a, b], "text_only" if case == "text_only" else "spatial"),
        trusted_native="E09" if case == "native" else None,
    )
    assert result.chosen == ["t"] and result.status == "needs_review"
    assert result.alternatives[0]["text"] == longer
