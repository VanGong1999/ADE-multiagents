"""Year-prefixed procurement IDs and monetary evidence on adjacent lines."""

import pytest
from tests.unit.test_contract_names import fields

PRICE = "2.3甲乙双方确定本合同总价款为人民币：12000元（大写：人"
WORDS = "民币壹万贰仟元整）。合同总价包含运输、安装。"


@pytest.mark.parametrize("code", ["（2024）沪合第037号", "(2025)京采购合第123号"])
def test_public_contract_number(code):
    field = fields("合同编号：" + code)["contract_no"]
    assert field["raw"] == field["normalized"] == code
    assert field["disposition"] == "needs_review"


@pytest.mark.parametrize(
    "code", ["（2024)沪合第037号", "（2024）第37号", "（2024）沪合第O37号", "（2024）沪合第123号附录"]
)
def test_unverified_id(code):
    assert fields("合同编号：" + code)["contract_no"]["normalized"] is None


def test_total_with_payment_schedule():
    f = fields(PRICE, WORDS, "预付款为合同总价的50%，人民币6000元。", "违约金不超过合同总价款的30%。")[
        "amount"
    ]
    assert f["normalized"] == "12000" and f["raw"] == "12000元"
    assert f["cny_check"]["raw"] == "壹万贰仟元整"
    assert f["cny_check"]["status"] == "match"
    assert f["evidence"][0]["atom_id"] != f["cny_check"]["citation"]["atom_id"]
    assert f["disposition"] == "needs_review"


def test_hold_if_words_disagree():
    f = fields(PRICE, WORDS.replace("贰", "叁"))["amount"]
    assert f["normalized"] is None and f["cny_check"]["status"] == "mismatch"


@pytest.mark.parametrize(
    "lines",
    [
        (PRICE,),
        (PRICE, "分隔", WORDS),
        (PRICE.replace("确定", "预付"), WORDS),
        (PRICE, WORDS.replace("包含运输、安装。", "为13000元。")),
    ],
)
def test_incomplete_or_qualified(lines):
    assert fields(*lines)["amount"]["normalized"] is None


def test_year_is_not_the_full_number():
    from tests.unit.extraction_helpers import Builder, page_artifacts
    from tests.unit.test_contract_names import SCHEMA

    from omniocr.extraction.grounding import GroundingContext, ground
    from omniocr.extraction.parse import Proposal

    rev = Builder([["合同编号：（2024）沪合第037号"]]).build()
    ctx = GroundingContext.build(rev, page_artifacts(rev), SCHEMA)
    proposal = Proposal("model", 0, "contract_no", "contract_no", None, "2024", ("p0-l0",), None)
    assert not ground(proposal, SCHEMA.by_path()["contract_no"], ctx).supported


def test_complete_mineru_paragraph_has_two_disjoint_literal_spans():
    line = (PRICE + WORDS).replace("：", ":").replace("）", ")")
    field = fields(line, "甲方支付合同总价的50%为预付款，即人民币:6000元。")["amount"]
    assert field["normalized"] == "12000" and field["disposition"] == "needs_review"
    check = field["cny_check"]
    assert check["status"] == "match" and check["raw"] == "壹万贰仟元整"
    a, b = field["evidence"][0], check["citation"]
    assert a["atom_id"] == b["atom_id"] and a["text_span"][1] < b["text_span"][0]
    assert line[slice(*a["text_span"])] == "12000元" and line[slice(*b["text_span"])] == check["raw"]
    wrong = fields(line.replace("12000", "13000"))["amount"]
    assert wrong["normalized"] is None and wrong["cny_check"]["status"] == "mismatch"


@pytest.mark.parametrize(
    "line",
    [
        (PRICE + WORDS).replace("确定", "暂估"),
        (PRICE + WORDS).replace("运输、安装", "运输、税费另计"),
        (PRICE + WORDS).replace("运输、安装", "运输、不含税"),
        (PRICE + WORDS).replace("运输、安装", "运输、安装300元"),
        (PRICE + WORDS).replace("运输、安装", "运输、安装贰佰元"),
        (PRICE + WORDS).replace("大写：人民币", "大写：民币"),
        PRICE + WORDS + "另付费用。",
    ],
)
def test_no_unqualified_total_from_modified_paragraph(line):
    assert fields(line)["amount"]["normalized"] is None


def test_model_cannot_claim_partial_total():
    from tests.unit.extraction_helpers import Builder, page_artifacts
    from tests.unit.test_contract_names import SCHEMA

    from omniocr.extraction.grounding import GroundingContext, ground
    from omniocr.extraction.parse import Proposal

    rev = Builder([[PRICE + WORDS]]).build()
    ctx = GroundingContext.build(rev, page_artifacts(rev), SCHEMA)
    for value in ("2000元", "1200", "壹万贰仟元整"):
        proposal = Proposal("model", 0, "amount", "amount", None, value, ("p0-l0",), None)
        assert not ground(proposal, SCHEMA.by_path()["amount"], ctx).supported
    normalized = Proposal("model", 0, "amount", "amount", None, "12000", ("p0-l0",), None)
    reading = ground(normalized, SCHEMA.by_path()["amount"], ctx)
    assert reading.supported and reading.raw == "12000元" and reading.kind == "normalized"
