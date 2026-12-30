"""Printed service totals require the complete clause and exact amount citations."""

import pytest
from tests.unit.extraction_helpers import Builder, page_artifacts
from tests.unit.test_contract_names import SCHEMA, fields

from omniocr.extraction.grounding import GroundingContext, ground
from omniocr.extraction.parse import Proposal
from omniocr.repair.price_band import regional_reading

PREFIX = "3.1.2 本合同价格为人民币（大写）伍万元整"
TAIL = "（￥50,000.00）（含税）"


@pytest.mark.parametrize(
    "lead,tail,status",
    [
        (PREFIX, TAIL, "match"),
        ("4.1 技术服务报酬总额为:人民币(大写)_伍万元整_", TAIL, "match"),
        ("技术咨询报酬总额为人民币（大写）伍万元整（", "50,000.00元）（含税）。", "match"),
        ("技术服务费总额为人民币（大写）伍万元整", TAIL.replace("50", "60"), "mismatch"),
        (PREFIX.replace("伍万", "伍万万"), TAIL, "unreadable"),
    ],
)
@pytest.mark.parametrize("inline", [True, False])
def test_clause_preserves_roles_and_spans(lead, tail, status, inline):
    lines = [lead + tail] if inline else [lead, tail]
    f = fields(*lines)["amount"]
    assert f["disposition"] == "needs_review"
    assert f["raw"] in lines[-1]
    assert f["cny_check"]["status"] == status
    assert f["cny_check"]["raw"] in lines[0]
    assert f["normalized"] == ("50000.00" if status == "match" else None)
    assert f["evidence"][0]["atom_id"].startswith("p0-l0" if inline else "p0-l1")


@pytest.mark.parametrize(
    "s",
    [
        "暂定" + PREFIX + TAIL,
        "预付" + PREFIX + TAIL,
        "1.2 合同价格为50000元",
        PREFIX + TAIL + "/月",
        PREFIX + TAIL + "，另加费用",
        PREFIX + TAIL.replace("含税", "不含税"),
        PREFIX + "（50000.00）（含税）",
        PREFIX + TAIL + "，每期支付",
        PREFIX + TAIL + "，不含税金额为40000元",
        PREFIX + TAIL.replace("￥", "美元"),
        "上年度技术服务报酬总额为人民币（大写）伍万元整" + TAIL,
        PREFIX + TAIL.replace("50,000", "5,0000"),
    ],
)
def test_never_normalize_qualified_or_incomplete_clause(s):
    assert fields(s)["amount"]["normalized"] is None
    rev = Builder([[s]]).build()
    atom = next(a for a in rev.pages[0].atoms if a.kind == "line")
    ctx = GroundingContext.build(rev, page_artifacts(rev), SCHEMA)
    raw = "50,000.00" if "50,000.00" in s else "50000"
    proposal = Proposal("model", 0, "amount", "amount", None, raw, (atom.atom_id,), None)
    assert not ground(proposal, SCHEMA.by_path()["amount"], ctx).supported


@pytest.mark.parametrize(
    "tail", ["，其中，不含税价为￥46,000.00，增值税￥4000.00", "，该合同价格包括乙方的费用。", "。"]
)
def test_regional_gross_pair_is_separate_from_following_net(tail):
    result = regional_reading([PREFIX, TAIL + tail])
    assert result == dict(
        status="match", digits="50,000.00", words="伍万元整", computed="50000.00", role="gross"
    )


@pytest.mark.parametrize(
    "lead,tail",
    [
        ("保证金" + PREFIX, TAIL),
        ("预付" + PREFIX, TAIL),
        (PREFIX, TAIL + "，另计￥3000.00"),
        (PREFIX, TAIL + PREFIX + TAIL),
        (PREFIX, TAIL + "，其中不含税价为￥12，合同总价另计"),
        (PREFIX, TAIL + "，实际以结算单为准"),
        ("暂定合同价格为人民币（大写）伍万元整", TAIL),
    ],
)
def test_no_gross_reading_for_ambiguous_role(lead, tail):
    assert regional_reading([lead, tail]) == {"status": "region_only"}


@pytest.mark.parametrize("inline", [False, True])
@pytest.mark.parametrize(("tax", "conflict"), [("4000.00", False), ("4000.01", True)])
def test_breakdown_veto_is_independent_of_words(tax, conflict, inline):
    tail = TAIL + f"，其中，不含税价人民币46,000.00元，增值税额为{tax}元。"
    result = fields(PREFIX + tail) if inline else fields(PREFIX, tail)
    amount = result["amount"]
    assert amount["raw"] == "￥50,000.00"
    assert amount["cny_check"]["status"] == "match"
    assert ("CNY_TAX_MISMATCH" in amount["reasons"]) == conflict
    assert amount["normalized"] == (None if conflict else "50000.00")
    assert amount["disposition"] == "needs_review"
