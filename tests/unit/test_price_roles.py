"""Contract-wide tax-inclusive price versus individual obligations."""

import pytest
from tests.unit.extraction_helpers import Builder, page_artifacts
from tests.unit.test_contract_names import SCHEMA, fields

from omniocr.extraction.grounding import GroundingContext, ground
from omniocr.extraction.parse import Proposal


@pytest.mark.parametrize("label", ["合同含税总价", "合同含税总金额", "合同价税合计"])
def test_inclusive_contract_total_has_literal_evidence(label):
    item = fields(f"本{label}为1,280.00元（大写：壹仟贰佰捌拾元整）")["amount"]
    assert item["raw"] == "1,280.00元" and item["normalized"] == "1280.00"
    assert item["disposition"] == "needs_review"
    assert item["cny_check"]["status"] == "match"


@pytest.mark.parametrize(
    "label",
    [
        "首期合同金额",
        "第2期合同总金额",
        "单价金额",
        "不含税总金额",
        "分期合同含税总价",
        "尾款合同价税合计",
        "合同金额：每期",
        "合同含税总价：单价",
        "合同金额：第三期",
    ],
)
def test_payment_is_not_a_total_even_with_a_clipped_proposal(label):
    line = f"{label}：1280元"
    rev = Builder([[line]]).build()
    ctx = GroundingContext.build(rev, page_artifacts(rev), SCHEMA)
    proposal = Proposal("model", 0, "amount", "amount", None, "1280", ("p0-l0",), None)
    assert not ground(proposal, SCHEMA.by_path()["amount"], ctx).supported
    assert fields(line)["amount"]["normalized"] is None


@pytest.mark.parametrize("prefix", ["支付50%", "30％的", "百分之二十", "支付 12.5 % 的本"])
def test_percentage_before_contract_label_cannot_be_a_total(prefix):
    line = prefix + "合同金额：1280元"
    rev = Builder([[line]]).build()
    ctx = GroundingContext.build(rev, page_artifacts(rev), SCHEMA)
    proposal = Proposal("model", 0, "amount", "amount", None, "1280", ("p0-l0",), None)
    assert not ground(proposal, SCHEMA.by_path()["amount"], ctx).supported
    assert fields(line)["amount"]["raw"] is None


def test_non_price_heading_and_instalment_do_not_obscure_a_total():
    lines = ["合同金额说明", "50%合同价款，即人民币壹万元整（￥10000元）"]
    assert fields(*lines)["amount"]["raw"] is None
    amount = fields(*lines, "税率6%，合同金额：20000元")["amount"]
    assert amount["normalized"] == "20000"
    assert "FIELD_CONFLICT" not in amount["reasons"]
    assert fields("合同金额：1O00元")["amount"]["raw"] == "1O00元"
