"""Explicit numeric and capital literals get separate original spans, including after a comma."""

from copy import deepcopy

import pytest
from tests.unit.test_contract_names import SCHEMA, fields
from tests.unit.test_partial_price_comparison import setup_rows
from tests.unit.test_printed_contract_forms import price

from omniocr.extraction.contract_price import figures_first_pair
from omniocr.extraction.grounding import GroundingContext, ground
from omniocr.extraction.parse import Proposal
from omniocr.extraction.synthetic import Builder, page_artifacts
from omniocr.pipeline.runner import Runner, StageFailure
from omniocr.review.gross_readings import compare_gross

TOTAL = "本合同含税总金额为人民币79,580.09元，大写：柒万玖仟伍佰捌拾元零玖分。"


@pytest.mark.parametrize(
    "head", ["3.1 本合同含税总价为", "合同价税合计：", "合同总金额（含税）为：", "本合同金额(含税):"]
)
@pytest.mark.parametrize("label", ["，大写：", ",人民币大写:", "；大写金额：人民币", ";（大写）:"])
def test_separated_source(head, label):
    text = head + "￥18,700.25元" + label + "壹万捌仟柒佰元贰角伍分。"
    rev, ctx, f = price([text])
    assert f["normalized"] == "18700.25" and f["disposition"] == "needs_review"
    assert f["cny_check"]["status"] == "match"
    assert text[slice(*f["evidence"][0]["text_span"])] == "￥18,700.25元"
    assert text[slice(*f["cny_check"]["citation"]["text_span"])] == "壹万捌仟柒佰元贰角伍分"
    assert Runner._field_reviews(rev, [f], ctx, set())
    broken = deepcopy(f)
    broken["cny_check"]["raw"] = "壹万捌仟柒佰元贰角陆分"
    with pytest.raises(StageFailure):
        Runner._field_reviews(rev, [broken], ctx, set())


@pytest.mark.parametrize(
    "old,new",
    [
        ("本合同", "预计本合同"),
        ("本合同", "旧合同"),
        ("含税", "不含税"),
        ("含税总金额", "单价"),
        ("含税总金额", "首期金额"),
        ("人民币", "美元"),
        ("人民币", "负人民币"),
        ("人民币", "人民币-"),
        ("79,580", "79,58"),
        ("79,580", "79 580"),
        ("79,580", "79,,580"),
        ("580.09", "580.099"),
        ("元，", "元，另付"),
        ("，大写", "，首期大写"),
        ("元，", "万元，"),
        ("元，", "元，税率6%，"),
        ("。", "，其中税额100元。"),
        ("。", "，另计费用"),
        ("。", "（不含税）"),
        ("。", "美元"),
        ("玖仟", "预付款"),
        ("玖仟", "与合同"),
        ("零玖分", "玖角美元"),
        ("，大写", "，美元大写"),
    ],
)
def test_do_not_ignore_qualifiers_or_merge_digits(old, new):
    line = TOTAL.replace(old, new)
    assert line != TOTAL
    assert figures_first_pair(line) is None
    assert fields(line)["amount"]["normalized"] is None


@pytest.mark.parametrize("raw", ["79", "580.09元", "79,580", "9,580.09元", "玖仟伍佰捌拾", "09元"])
def test_model_cannot_select_clipped_price(raw):
    rev = Builder([[TOTAL]]).build()
    ctx = GroundingContext.build(rev, page_artifacts(rev), SCHEMA)
    p = Proposal("model", 0, "amount", "amount", None, raw, ("p0-l0",), None)
    assert not ground(p, SCHEMA.by_path()["amount"], ctx).supported


@pytest.mark.parametrize(
    "old,new,expected",
    [("柒万", "肆万", "mismatch"), ("捌拾", "抽拾", "unreadable"), ("零玖分", "玖角", "mismatch")],
)
@pytest.mark.parametrize("order", ["before", "after"])
def test_ade_keeps_veto(old, new, expected, order):
    line = (
        TOTAL
        if order == "before"
        else "本合同价税合计为人民币（大写）柒万玖仟伍佰捌拾元零玖分，（小写）￥79,580.09元（含税）。"
    )
    rev, ctx, f = price([line.replace(old, new)])
    assert f["normalized"] is None and f["cny_check"]["status"] == expected
    assert Runner._field_reviews(rev, [f], ctx, set())
    f["normalized"] = "79580.09"
    with pytest.raises(StageFailure):
        Runner._field_reviews(rev, [f], ctx, set())


def test_equal_sequence_with_shifted_decimal_does_not_mean_agreement():
    _, args = setup_rows("closed", "零贰分", ".02")
    doc = args[0]
    doc["candidates"][0]["text"] = "本合同价格为人民币（大写）陆佰贰拾万零贰元整（￥62"
    doc["candidates"][2]["text"] = "00002）（含税）"
    matrix, _ = compare_gross(*args)
    assert matrix["status"] == "punctuation"
    assert matrix["readings"][0]["digits"] == "62\n00002"


@pytest.mark.parametrize("character", ["抽", "参", "什", "喜", "拥", "揽", "融"])
def test_damaged_capital_does_not_change_digit_span(character):
    text = f"6.5 本合同价税合计为人民币（大写）肆万{character}仟元整，（小写）￥42,000.00元（含税）。"
    rev, ctx, f = price([text])
    assert f["normalized"] is None and f["raw"] == "￥42,000.00元"
    assert f["cny_check"]["status"] == "unreadable"
    assert f["cny_check"]["raw"] == f"肆万{character}仟元整"
    assert "CNY_WORDS_UNREADABLE" in Runner._field_reviews(rev, [f], ctx, set())[0]["reasons"]


@pytest.mark.parametrize(
    "term", ["未税", "不含税", "预付款", "另行支付", "错行", "保证金", "含税暂估", "单价"]
)
def test_unrelated_label_cannot_validate_a_clause(term):
    text = f"6.5 本合同价税合计为人民币（大写）肆万贰仟元整，（小写）￥42,000.00元（{term}）。"
    assert fields(text)["amount"]["normalized"] is None
