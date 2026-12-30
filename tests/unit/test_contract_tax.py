"""An explicit total can precede a tax breakdown. The tax is never the total."""

import pytest
from tests.unit.extraction_helpers import Builder, page_artifacts
from tests.unit.test_contract_names import SCHEMA, fields

from omniocr.extraction.grounding import GroundingContext, ground
from omniocr.extraction.parse import Proposal


@pytest.mark.parametrize(
    ("lines", "raw"),
    [
        (["合同总价：1,130.00元，其中税额130.00元。"], "1,130.00元"),
        (["本合同总价为人民币 1,130.00 元，其中不含税价为1000元，增值税额130元。"], "人民币 1,130.00 元"),
        (["合同价款（含税）：￥1,130.00元（税率13%）"], "￥1,130.00元"),
        (["合同总金额：", "1,130.00元，税率为13%，税额130元"], "1,130.00元"),
        (["合同金额：1130元，含税，税率13%"], "1130元"),
        (["合同总价：1130元，其中不含税金额1000元，税额130元"], "1130元"),
        (["合同金额：1130元，其中不含税价1000元，增值税130元"], "1130元"),
        (["合同金额：1130元，税率为13%，其中税额为130元"], "1130元"),
        (["合同金额：1130元，其中增值税税率为13%"], "1130元"),
    ],
)
def test_price_with_separate_tax_clause(lines, raw):
    field = fields(*lines)["amount"]
    assert field["raw"] == raw
    assert field["normalized"] in {"1130", "1130.00"}
    assert field["disposition"] == "needs_review"
    assert field["evidence"][0]["atom_id"] == f"p0-l{len(lines) - 1}"
    assert not field["alternatives"]


@pytest.mark.parametrize(
    "line",
    [
        "合同总价为1130元，不含税，税率13%",
        "合同金额：1130元（不含税）",
        "合同金额：1130万元，税率13%",
        "合同金额：1130元至2000元，税率13%",
        "暂定合同金额：1130元，税率13%",
        "合同金额：约1130元，税额130元",
        "合同总价的10%为1130元，税率13%",
        "合同总价：1130元，其中税额130元，实际总价1250元",
        "合同总价：1130元，税率13%，大写壹仟元整",
        "合同总价：1130元，税额未确定，金额另议",
        "合同总价：USD 1130元，税率13%",
    ],
)
def test_no_qualified_or_ambiguous_price(line):
    assert fields(line)["amount"]["normalized"] is None


@pytest.mark.parametrize(
    ("line", "candidate"),
    [
        ("合同总价：1130元，其中税额130元", "130"),
        ("合同总价：1130元，其中不含税价1000元", "1000"),
        ("合同总价：1130元，税率13%", "13"),
        ("合同总价的10%为1130元", "1130"),
        ("合同总价：1130元（不含税）", "1130"),
        ("合同总价：1130万元", "1130"),
        ("合同总价：1130元至2000元", "1130"),
        ("合同总价：预付1130元", "1130"),
    ],
)
def test_model_cannot_borrow_a_subamount_or_clip_units(line, candidate):
    rev = Builder([[line]]).build()
    ctx = GroundingContext.build(rev, page_artifacts(rev), SCHEMA)
    proposal = Proposal("model", 0, "amount", "amount", None, candidate, ("p0-l0",), None)
    assert not ground(proposal, SCHEMA.by_path()["amount"], ctx).supported


def test_tax_metadata_does_not_disable_adjacent_written_price_verification():
    f = fields("合同金额：1130元，税率13%", "金额大写：壹仟元整")["amount"]
    assert f["raw"] == "1130元" and f["normalized"] is None
    assert f["cny_check"]["status"] == "mismatch"


@pytest.mark.parametrize("tax", ["130.00", "13.00"])
def test_net_plus_tax_is_a_veto_only(tax):
    f = fields(f"合同总价：1,130.00元，其中不含税价1000元，税额{tax}元")["amount"]
    assert f["raw"] == "1,130.00元" and f["disposition"] == "needs_review"
    if tax == "130.00":
        assert f["normalized"] == "1130.00"
    else:
        assert f["normalized"] is None and "CNY_TAX_MISMATCH" in f["reasons"]


@pytest.mark.parametrize(
    "label",
    [
        "最高合同金额",
        "预算合同金额",
        "合同金额上限为",
        "合同金额不得超过",
        "合同金额（限额）",
        "合同金额封顶价为",
    ],
)
def test_price_ceiling_cannot_support_a_contract_total(label):
    line = label + "：100.00元"
    assert fields(line)["amount"]["normalized"] is None
    rev = Builder([[line]]).build()
    ctx = GroundingContext.build(rev, page_artifacts(rev), SCHEMA)
    p = Proposal("model", 0, "amount", "amount", None, "100.00元", ("p0-l0",), None)
    assert not ground(p, SCHEMA.by_path()["amount"], ctx).supported


@pytest.mark.parametrize(("words", "status"), [("壹仟壹佰叁拾元整", "match"), ("壹仟元整", "mismatch")])
def test_tax_hold_does_not_erase_the_original_digit_comparison(words, status):
    f = fields("合同金额：1130元，其中不含税价1000元，税额13元", "金额大写：" + words)["amount"]
    assert f["normalized"] is None and f["raw"] == "1130元"
    assert f["cny_check"]["status"] == status
    assert "CNY_TAX_MISMATCH" in f["reasons"]
    assert "CNY_WORDS_UNREADABLE" not in f["reasons"]
    assert ("CNY_WORDS_MISMATCH" in f["reasons"]) == (status == "mismatch")


@pytest.mark.parametrize("inline", [True, False])
def test_gross_clause_keeps_both_conflicts(inline):
    head = "本合同价格为人民币（大写）伍万元整"
    tail = "（￥50,001.00）（含税），其中，不含税价人民币46,000.00元，增值税额为4000.00元。"
    f = (fields(head + tail) if inline else fields(head, tail))["amount"]
    assert f["normalized"] is None and f["cny_check"]["status"] == "mismatch"
    assert {"CNY_WORDS_MISMATCH", "CNY_TAX_MISMATCH"} <= set(f["reasons"])


@pytest.mark.parametrize("component", ["10 00", "1000. 00", "1， 000", "１００ ０", "1000 ．00"])
def test_tax_breakdown_never_repairs_split_digits(component):
    line = f"合同金额：1130元，其中不含税价{component}元，税额130元"
    assert fields(line)["amount"]["normalized"] is None
    rev = Builder([[line]]).build()
    ctx = GroundingContext.build(rev, page_artifacts(rev), SCHEMA)
    proposal = Proposal("model", 0, "amount", "amount", None, "1130元", ("p0-l0",), None)
    assert not ground(proposal, SCHEMA.by_path()["amount"], ctx).supported
