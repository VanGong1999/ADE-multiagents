"""Printed underscores are not digits or wildcard characters."""

import pytest
from tests.unit.test_contract_names import fields

HEADER = "3.6 本合同价格为人民币（大写）叁万伍仟陆佰柒拾捌元整"
LITERAL = "35,678.00"
ROW = "（￥___35,678.00＿）（含税）"


@pytest.mark.parametrize("wrapped", [False, True])
@pytest.mark.parametrize("rule", ["＿", "__", "____________"])
@pytest.mark.parametrize("suffix", ["。", "，其中，不含税价格人民币___叁万"])
def test_recovers_literal_only(wrapped, rule, suffix):
    ending = ROW.replace("___", rule) + suffix
    lines = [HEADER, ending] if wrapped else [HEADER + ending]
    f = fields(*lines)["amount"]
    assert f["normalized"] == "35678.00" and f["raw"] == LITERAL, f
    assert f["disposition"] == "needs_review" and "AMOUNT_FORM_REVIEW" in f["reasons"]
    assert f["cny_check"]["status"] == "match"
    assert f["evidence"][0]["atom_id"].startswith("p0-l" + str(int(wrapped)))
    assert ("CNY_NET_CONTINUATION" in f["reasons"]) == (suffix != "。")


@pytest.mark.parametrize(
    "marker",
    [
        "￥_____________35,678.00",
        "￥_35,_678.00",
        "￥_35,678._0",
        "Y_35,678.00",
        "￥_35,678.00万",
        "￥_35,678.00%",
        "￥_35,678.00_8",
        "￥_35.678.00",
        "￥_35,678",
        "￥_35,679.00",
        "￥_-35,678.00",
    ],
)
def test_never_complete_a_gap(marker):
    assert not fields(HEADER, "（" + marker + "）（含税）")["amount"]["normalized"]


def test_numeric_breakdown_still_vetoes_ruled_amount():
    f = fields(HEADER, ROW + "，其中不含税价为31000元，税额为4000元。")["amount"]
    assert not f["normalized"] and "CNY_TAX_MISMATCH" in f["reasons"]


@pytest.mark.parametrize("case", ["aligned", "single", "other_column", "gap", "mismatch", "extra"])
def test_regional_input_preserves_amount(case):
    from omniocr.repair.mobile_band import price_reading

    text = ROW.replace("678", "679") if case == "mismatch" else ROW
    if case == "gap":
        text = text.replace("678", "6_78")
    if case == "extra":
        text += " / 月"
    lines = [HEADER, text] if case != "single" else [HEADER + text]
    polys = [
        [[x, y], [x + 120, y], [x + 120, y + 12], [x, y + 12]]
        for x, y in [(20, 10), (220 if case == "other_column" else 20, 26)]
    ]
    result = price_reading(lines, polys[: len(lines)])
    if case in {"gap", "extra", "other_column"}:
        assert not result or result["status"] == "region_only"
    else:
        assert result and result["status"] == ("mismatch" if case == "mismatch" else "match")
        assert result["digits"] in text and result["computed"] == "35678.00"
