"""Only a complete, explicit currency pair may use one thousands-boundary wrap."""

import pytest

from omniocr.repair.price_band import regional_reading

TITLE = "4.5 本合同价格为人民币（大写）叁万零壹元整_（"
SUFFIX = "）（含税）"


@pytest.mark.parametrize(("tail", "status"), [("001.00", "match"), ("002.00", "mismatch")])
def test_keep_the_break_and_compare_both_forms_of_currency(tail, status):
    lines = [TITLE + "￥30，", " " + tail + SUFFIX + "，其中不含税价为28000元，税额为2001元。"]
    pair = regional_reading(lines)
    assert pair and pair["status"] == status and pair["tax_status"] == status
    assert pair["digits"] == "30，\n " + tail and pair["digit_layout"] == "wrapped"
    assert pair["computed"] == "30001.00"
    assert not (regional_reading(lines, legacy=True) or {}).get("role")


@pytest.mark.parametrize(
    "tokens",
    [
        ["￥30", "001.00"],
        ["￥30,", "01.00"],
        ["￥30,", "001.", "00"],
        ["￥30,", "001"],
        ["￥30,", "001.00元/月"],
        ["￥30,", "税额001.00"],
        ["￥30,", "000,", "001.00"],
        ["30,", "001.00元"],
        ["￥30,", "", "001.00"],
        ["￥30,", "01O.00"],
    ],
)
def test_no_guessing_other_digit_layouts(tokens):
    lines = tokens.copy()
    lines[0] = TITLE + lines[0]
    lines[-1] += SUFFIX
    assert not (regional_reading(lines) or {}).get("digits")
