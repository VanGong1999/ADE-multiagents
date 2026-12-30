"""Two complete observations, two physical source spans and one contract role."""

import pytest
from tests.unit.extraction_helpers import Builder, box, page_artifacts
from tests.unit.test_contract_names import SCHEMA, fields

from omniocr.extraction.grounding import GroundingContext, ground
from omniocr.extraction.parse import Proposal

LEAD = "本合同总价为人民币（大写）壹拾贰万元整"
SECOND = "（小写：￥120,000.00）"


@pytest.mark.parametrize(
    ("first", "second", "raw", "status"),
    [
        (LEAD, SECOND, "￥120,000.00", "match"),
        (LEAD + "，", "小写：120000元", "120000元", "match"),
        ("合同含税总价（大写）：人民币壹拾贰万元整", "(￥130,000.00)", "￥130,000.00", "mismatch"),
        ("合同金额（大写）壹拾万万元整", "（小写）120000元", "120000元", "unreadable"),
        ("合同价款为人民币壹拾贰万元整", "（小写）１２００００元", "１２００００元", "match"),
    ],
)
def test_two_line_contract_price(first, second, raw, status):
    item = fields(first, second)["amount"]
    assert item["raw"] == raw
    assert item["disposition"] == "needs_review"
    comparison = item["cny_check"]
    assert comparison["status"] == status
    assert comparison["citation"]["atom_id"].startswith("p0-l0")
    assert item["evidence"][0]["atom_id"].startswith("p0-l1")
    assert first[slice(*comparison["citation"]["text_span"])] == comparison["raw"]
    assert item["normalized"] in ({"120000.00", "120000"} if status == "match" else {None})


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("预付" + LEAD, SECOND),
        ("分期合同金额（大写）：壹拾贰万元整", SECOND),
        (LEAD, "120000元"),
        (LEAD, "（小写：120000美元）"),
        (LEAD, "首期（小写：120000元）"),
        (LEAD + "（小写：￥120,", "000.00）"),
        (LEAD[:-3], "万元整（小写：120000元）"),
        (LEAD, SECOND + "另计税款"),
        (LEAD, "（小写：120000元/月）"),
    ],
)
def test_no_joining_numbers_or_misassigned_payment(first, second):
    item = fields(first, second)["amount"]
    assert item["normalized"] is None
    assert "cny_check" not in item


@pytest.mark.parametrize(
    "mode", ["column", "overlap", "gap", "no_box", "other_page", "no_render", "intervening", "clipped"]
)
def test_model_cannot_borrow_neighbor(mode):
    pages = [[LEAD, SECOND]]
    if mode == "other_page":
        pages = [[LEAD], [SECOND]]
    if mode == "intervening":
        pages = [[LEAD, "支付安排", SECOND]]
    rev = Builder(pages).build()
    atom = next(a for a in rev.pages[-1].atoms if a.kind == "line" and a.text == SECOND)
    changes = {
        "column": box(500, 40, 700, 60),
        "overlap": box(10, 10, 210, 30),
        "gap": box(10, 110, 200, 130),
        "no_box": None,
    }
    if mode in changes:
        atoms = rev.pages[-1].atoms
        atoms[atoms.index(atom)] = atom.model_copy(update={"polygon": changes[mode]})
    ctx = GroundingContext.build(rev, {} if mode == "no_render" else page_artifacts(rev), SCHEMA)
    value = "120,000.00" if mode == "clipped" else "￥120,000.00"
    proposal = Proposal("model", 0, "amount", "amount", None, value, (atom.atom_id,), None)
    assert not ground(proposal, SCHEMA.by_path()["amount"], ctx).supported


def test_semicolon_currency_needs_a_complete_total_and_agreeing_words():
    lead = "合同总价：人民币大写：壹拾贰万元整元；"
    amount = fields(lead + "￥120000.00元。")["amount"]
    assert amount["normalized"] == "120000.00" and amount["cny_check"]["status"] == "match"
    assert amount["disposition"] == "needs_review"
    for suffix in (
        "￥130000.00元。",
        "￥120000.00元另加运费",
        "￥120000.00万元",
        "￥120000.00元；￥20000.00元",
    ):
        assert fields(lead + suffix)["amount"]["normalized"] is None
