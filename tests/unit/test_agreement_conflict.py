"""The most arithmetically consistent line may describe a prior agreement."""

import pytest
from tests.unit.extraction_helpers import box
from tests.unit.test_contract_names import fields

from omniocr.fusion.align import Member, Region
from omniocr.fusion.arbitrate import arbitrate


def _pair(a, b, case="aligned"):
    first = Member("a", "E09", "tesseract", a, box(30, 50, 850, 90), 0)
    second = Member(
        "b",
        "E10",
        "ppocrv5-mobile" if case != "related" else "tesseract",
        b,
        None
        if case == "unlocated"
        else box(34, 270, 862, 317)
        if case == "other_row"
        else box(34, 50, 862, 90),
        1,
    )
    return arbitrate(
        Region("r", [first, second], "text_only" if case == "text" else "spatial"),
        trusted_native="E09" if case == "native" else None,
        accept=lambda _: True,
    )


GROSS = "协议含税总价为12,500元，其中不含税价11000元，税额1500元。"


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("prefix", ["原", "上期", "暂定", "前次", "变更前", "预计", "参考", "不超过"])
def test_keep_the_qualifier_even_when_the_other_line_balances(prefix, reverse):
    a = "3.2 " + GROSS
    b = "3.2 " + prefix + GROSS
    result = _pair(b, a) if reverse else _pair(a, b)
    assert result.status == "needs_review" and result.support == 1
    assert result.text == b and result.chosen == (["a"] if reverse else ["b"])
    assert result.alternatives[0]["text"] == a
    assert "price_scope_disagreement" in result.reasons
    assert fields(result.text)["amount"]["normalized"] is None


@pytest.mark.parametrize("prefix", ["原有", "预计", "上期", "调整前", "暂估", "旧", "变更前", "参考", "拟定"])
def test_qualified_contract_cannot_be_selected_by_generic_amount_alias(prefix):
    f = fields(prefix + "合同金额：12500元（含税）", "合同总价（含税）：14500元")["amount"]
    assert f["normalized"] == "14500" and not f["alternatives"]


@pytest.mark.parametrize("case", ["other_row", "unlocated", "related", "native", "text"])
def test_arithmetic_cannot_override_binding_and_geometry(case):
    decision = _pair("原" + GROSS, GROSS, case)
    assert decision.text == "原" + GROSS
    assert "printed_contract_tie_break" not in decision.reasons


def test_mismatched_digits_or_heading_cannot_be_repaired_by_scope_preference():
    for other in (GROSS.replace("500", "400"), GROSS.replace("协议", "合同")):
        d = _pair(GROSS, "原" + other)
        assert "price_scope_disagreement" not in d.reasons and d.status == "needs_review"
        assert d.text == GROSS and d.alternatives[0]["text"] == "原" + other


def test_one_missing_negative_marker_can_reverse_the_tax_basis():
    gross = "协议总价（含税）：人民币500元"
    net = "协议总价(不含税)：人民币500元"
    decision = _pair(gross, net)
    assert decision.text == net and decision.status == "needs_review"
    assert "price_scope_disagreement" in decision.reasons
    assert fields(net)["amount"]["normalized"] is None
