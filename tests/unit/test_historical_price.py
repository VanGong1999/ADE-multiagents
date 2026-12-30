"""Old prices cannot become the current total just by appearing more often."""

import pytest
from tests.unit.extraction_helpers import Builder, Table, page_artifacts
from tests.unit.test_contract_names import SCHEMA, fields

from omniocr.extraction.grounding import GroundingContext, ground
from omniocr.extraction.parse import Proposal
from omniocr.repair.price_band import paired_reading
from omniocr.review.clues import split_price


@pytest.mark.parametrize(
    "label",
    [
        "变更前合同金额",
        "调整前的合同总金额",
        "原约定合同金额",
        "上次合同金额",
        "旧合同总金额",
        "原合同约定的合同金额",
        "补充协议签订前合同金额",
        "原采购合同总金额",
        "历史合同金额",
        "Original Contract Amount",
        "Previous Total Amount",
        "合同总金额（变更前）",
        "合同金额（原价）",
    ],
)
def test_repeated_old_total_cannot_outvote_current(label):
    old = label + "：12000.00元"
    amount = fields(old, old, "本合同金额：15600.00元")["amount"]
    assert amount["normalized"] == "15600.00"
    assert amount["disposition"] == "needs_review"
    assert "FIELD_CONFLICT" not in amount["reasons"]
    assert not fields(old)["amount"]["normalized"]


@pytest.mark.parametrize(
    "label", ["变更后合同总价", "调整后的合同价款", "修订后合同含税总金额", "本合同总金额"]
)
def test_explicit_current_label(label):
    assert fields(label + "：15600元")["amount"]["normalized"] == "15600"
    assert fields("预计" + label + "：15600元")["amount"]["normalized"] is None


@pytest.mark.parametrize(
    "lines",
    [
        ["变更前合同金额：12000元"],
        ["合同金额（调整前）：12000元"],
        ["合同金额：12000元（变更前）"],
        ["旧合同总金额：", "12000元"],
        ["合同金额（原价）：", "12000元"],
        ["合同金额（原价）：12000元"],
        ["合同金额：12000元（原合同）"],
        [Table([["变更前合同金额"], ["12000元"]])],
    ],
)
def test_model_cannot_clip_old_price(lines):
    rev = Builder([lines]).build()
    ctx = GroundingContext.build(rev, page_artifacts(rev), SCHEMA)
    atom = next(a for a in rev.pages[0].atoms if a.kind == "line" and "12000" in a.text)
    proposal = Proposal("model", 0, "amount", "amount", None, "12000元", (atom.atom_id,), None)
    assert not ground(proposal, SCHEMA.by_path()["amount"], ctx).supported


def test_review_hints_do_not_promote_historical_prices():
    old = "变更前合同总金额为人民币（大写）壹万贰仟元整"
    tail = "（￥12000.00）"
    assert split_price(old, tail) is None
    assert paired_reading([old, tail]) is None
    assert split_price(old.replace("变更前", "变更后"), tail)
    assert paired_reading([old.replace("变更前", "变更后"), tail])


@pytest.mark.parametrize(
    "label", ["原材料采购合同金额", "依据原协议，合同金额", "原合同已终止。本合同总金额", "合同金额"]
)
def test_current_price_is_not_disqualified_by_unrelated_history(label):
    assert fields(label + "：15600元")["amount"]["normalized"] == "15600"


def test_two_current_totals_still_conflict():
    amount = fields("旧合同金额：12000元", "变更后合同金额：15600元", "本合同金额：18000元")["amount"]
    assert "FIELD_CONFLICT" in amount["reasons"]
    assert {amount["normalized"], *[x["value"] for x in amount["alternatives"]]} == {"15600", "18000"}


@pytest.mark.parametrize("label", ["合同总价", "合同价款", "合同含税总价"])
@pytest.mark.parametrize("active", ["变更后", "调整后的", "现"])
def test_new_amount_after_prior_clause(label, active):
    line = f"变更前{label}：12000元，{active}{label}：15600元"
    amount = fields(line)["amount"]
    assert amount["normalized"] == "15600"
    assert line[slice(*amount["evidence"][0]["text_span"])] == "15600元"
