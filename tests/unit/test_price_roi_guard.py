import pytest
from tests.unit.test_contract_names import fields

from omniocr.repair.contract_format import alternate_format, format_source

BOX = (10, 10, 500, 65)
FIRST = "合同总价：￥123,4O0.00元"
LATER = "合同总价：￥123,400.00元"


def test_price_reread_is_literal_and_never_synthesizes_digits():
    field = fields(FIRST)["amount"]
    alt = alternate_format(field, FIRST, LATER, BOX, BOX)
    assert alt == {
        "original": "￥123,4O0.00元",
        "reading": "￥123,400.00元",
        "value": "123400.00",
        "index": 6,
    }
    assert field["normalized"] is None
    assert not alternate_format(field, FIRST, LATER, BOX, (100, 10, 500, 65))


@pytest.mark.parametrize(
    "line",
    [
        "合同总价：O123.00元",
        "合同总价：12O.OO元",
        "金额：12O0.00元",
        "首期合同金额：12O0.00元",
        "合同金额：12O0.00万元",
        "合同价款：12O0.00元/月",
        "合同价款：USD12O0.00",
        "合同总价：12O0.00元（不含税）",
        "合同金额：12O0.00%",
    ],
)
def test_unscoped_rereads_are_not_proposed(line):
    assert not format_source(fields(line)["amount"], line)


@pytest.mark.parametrize(
    "change",
    [
        {"unit": "USD"},
        {"normalized": "3000"},
        {"cny_check": {"status": "unreadable"}},
        {"alternatives": [{"value": "1000"}]},
        {"reasons": ["NUMBER_UNPARSEABLE", "AMOUNT_PREFIX_AMBIGUOUS"]},
    ],
)
def test_conflicted_price_never_uses_format_fallback(change):
    assert not format_source({**fields(FIRST)["amount"], **change}, FIRST)


@pytest.mark.parametrize(
    "new",
    [
        "合同总价：￥123,400.09元",
        "合同总价：￥123,4.0.00元",
        "合同总价：￥123400.00元",
        "合同金额：￥123,400.00元",
    ],
)
def test_unchanged_role_and_all_other_digits_required(new):
    assert not alternate_format(fields(FIRST)["amount"], FIRST, new, BOX, BOX)
