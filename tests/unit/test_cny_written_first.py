"""Literal reversed CNY pairs with two distinct spans in one OCR observation."""

import pytest
from tests.unit.extraction_helpers import Builder, page_artifacts
from tests.unit.test_contract_names import SCHEMA, fields

from omniocr.extraction.contract_price import written_first_pair
from omniocr.extraction.grounding import GroundingContext, ground
from omniocr.extraction.parse import Proposal


@pytest.mark.parametrize(
    ("line", "digits", "words", "status"),
    [
        (
            "2.2 合同金额：人民币 壹万贰仟 元整（￥12000.00 元整）。",
            "￥12000.00 元整",
            "壹万贰仟 元整",
            "match",
        ),
        ("本合同总价为人民币（大写）壹万贰仟元整（￥12,000.00）。", "￥12,000.00", "壹万贰仟元整", "match"),
        ("合同含税总价：大写：人民币壹万贰仟元整，小写：12000元", "12000元", "人民币壹万贰仟元整", "match"),
        (
            "合同价款(含税)：大写壹 万 贰 仟 圆 正 (小写) １２，０００．００",
            "１２，０００．００",
            "壹 万 贰 仟 圆 正",
            "match",
        ),
        ("合同金额（大写）：壹万贰仟元整（小写：12500元）", "12500元", "壹万贰仟元整", "mismatch"),
        ("合同总金额（大写）壹万仟元整（小写）12000元", "12000元", "壹万仟元整", "unreadable"),
    ],
)
def test_reversed_total_evidence(line, digits, words, status):
    field = fields(line)["amount"]
    assert field["raw"] == digits
    check = field["cny_check"]
    assert check["status"] == status and check["raw"] == words
    assert line[slice(*check["citation"]["text_span"])] == words
    assert check["citation"]["text_span"][1] <= field["evidence"][0]["text_span"][0]
    assert field["disposition"] == "needs_review"
    if status == "match":
        assert field["normalized"] in {"12000.00", "12000"}
    else:
        assert field["normalized"] is None


@pytest.mark.parametrize(
    "tail",
    [
        "（12000）",
        "（￥12000万元）",
        "（￥12000）另加税费",
        "（￥12000元",
        "（￥12000）至（￥18000）",
        "小写：12000元/期",
        "小写：12000.00%",
        "（小写：USD12000）",
    ],
)
def test_unbounded_or_qualified_pair(tail):
    text = "合同金额（大写）壹万贰仟元整" + tail
    assert written_first_pair(text) is None
    assert fields(text)["amount"]["normalized"] is None


def test_cannot_bypass_a_disagreement_by_clipping_the_currency():
    text = "合同金额（大写）：伍万元整（￥60,000.00）"
    rev = Builder([[text]]).build()
    ctx = GroundingContext.build(rev, page_artifacts(rev), SCHEMA)
    proposal = Proposal("model", 0, "amount", "amount", None, "60,000.00", ("p0-l0",), None)
    assert not ground(proposal, SCHEMA.by_path()["amount"], ctx).supported


@pytest.mark.parametrize(("tail", "status"), [("（￥20,000.00）", "match"), ("，小写：30000元", "mismatch")])
def test_financial_spelling_after_rmb_without_an_explicit_uppercase_marker(tail, status):
    line = "本合同价款为人民币贰万元整" + tail
    result = fields(line)["amount"]
    assert result["cny_check"]["status"] == status
    assert result["cny_check"]["raw"] == "贰万元整"
    assert result["normalized"] == ("20000.00" if status == "match" else None)


def test_definition_and_cross_references_are_not_prices():
    total = "2.2合同金额：人民币壹万贰仟元整（￥12000.00元整）。"
    f = fields(
        "1.2“合同金额”系指根据合同约定应付的价款",
        total,
        "本合同金额见本合同主要要素。",
        "费用包含在该合同金额中，",
        "税费均计入合同金额中。",
    )["amount"]
    assert f["normalized"] == "12000.00" and "FIELD_CONFLICT" not in f["reasons"]
    assert "FIELD_CONFLICT" in fields(total, "合同金额：13000元")["amount"]["reasons"]
