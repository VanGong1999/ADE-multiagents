import pytest
from tests.unit.test_contract_names import fields

from omniocr.repair.price_band import regional_reading

LEAD = "4.9 本合同价格为人民币（大写）叁万零壹元整"
GROSS = "（￥30,001.00）（含税）"
DETAIL = "，其中，不含税价为人民币 28,000.00 元， 增值税税额为 2,001.00 元。"


@pytest.mark.parametrize("tax,status", [("2,001.00", "match"), ("2,000.99", "mismatch")])
@pytest.mark.parametrize("wrapped", [True, False])
def test_spaced_explicit_tax_check(tax, status, wrapped):
    tail = GROSS + DETAIL.replace("2,001.00", tax)
    parts = [LEAD, tail] if wrapped else [LEAD + tail]
    pair = regional_reading(parts)
    assert pair["status"] == "match" and pair["tax_status"] == status
    assert pair["net"] == "28,000.00" and pair["tax"] == tax
    assert pair["tax_sum"] == ("30001.00" if status == "match" else "30000.99")
    f = fields(*parts)["amount"]
    assert f["normalized"] == ("30001.00" if status == "match" else None)
    assert f["disposition"] == "needs_review"
    assert ("CNY_TAX_MISMATCH" in f["reasons"]) == (status == "mismatch")


@pytest.mark.parametrize(
    "fragment",
    [
        "不含税价为人民币 28,000.00 元，税率 6%",
        "不含税价为人民币 28,000.00 元，税额为人民币",
        "不含税价为人民币 28,000.00 美元，税额为 2,001.00 元",
        "不含税价为人民币 28,000.00 元，税额为 2,00 1.00 元",
        "不含税价为人民币 28,000.00 元，税额为 2,001.00 元，尾款为300元",
        "不含税价为人民币 28,000.00 元，税额为 2,001.00 万元",
    ],
)
def test_partial_or_ambiguous_breakdown_never_credited(fragment):
    reading = regional_reading([LEAD, GROSS + "，其中，" + fragment])
    assert reading and "tax_status" not in reading and "net" not in reading
