import pytest
from tests.unit.test_contract_names import fields

from omniocr.extraction.contract_price import TOTAL_LABELS
from omniocr.repair.price_band import regional_reading

TITLE = "6.2.1 本合同总价为人民币（大写）捌万叁仟元整"
TAIL = "（￥83,000.00）（含税），其中，不含税价为80,000.00元，税额为3,000.00元。"


@pytest.mark.parametrize("label", TOTAL_LABELS)
@pytest.mark.parametrize("wrapped", [False, True])
def test_numbered_gross_quotes_and_tax(label, wrapped):
    title = TITLE.replace("合同总价", label)
    lines = [title, TAIL] if wrapped else [title + TAIL]
    f = fields(*lines)["amount"]
    assert f["normalized"] == "83000.00" and f["disposition"] == "needs_review"
    assert f["raw"] == "￥83,000.00" and f["cny_check"]["raw"] == "捌万叁仟元整"
    band = regional_reading(lines)
    assert band and band["role"] == "gross" and band["tax_status"] == "match"


@pytest.mark.parametrize("prefix", ["预付", "罚金", "分期", "预计", "上年度", "暂定"])
def test_qualified_numbered_price_rejected(prefix):
    line = TITLE.replace("本合同", prefix + "合同") + TAIL
    assert fields(line)["amount"]["normalized"] is None
    assert regional_reading([line]) == {"status": "region_only"}


def test_numbered_gross_veto():
    lines = [TITLE, TAIL.replace("3,000.00元", "3,000.01元")]
    f = fields(*lines)["amount"]
    assert f["normalized"] is None and "CNY_TAX_MISMATCH" in f["reasons"]
    assert regional_reading(lines)["tax_status"] == "mismatch"


@pytest.mark.parametrize(
    "literal", ["_2024_年_02_月_29_日", "２０２４＿年０２＿月２９＿日", "__2024 年 02 月 29 日__"]
)
def test_date_stencil(literal):
    f = fields("签约日期：" + literal)["sign_date"]
    assert f["normalized"] == "2024-02-29" and f["raw"] == literal
    assert f["disposition"] == "needs_review"


@pytest.mark.parametrize(
    "literal",
    [
        "_2023_年_02_月_29_日",
        "20_24年02月29日",
        "2024年0_2月29日",
        "2024年02月2_日",
        "2024年_2_月29日",
        "2024年02月__日",
        "2024年02月29日_至03月01日",
    ],
)
def test_no_reconstruction(literal):
    assert fields("签约日期：" + literal)["sign_date"]["normalized"] is None
