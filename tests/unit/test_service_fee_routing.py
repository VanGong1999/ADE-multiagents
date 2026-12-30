"""Ranking survives repair planning, and reads recorded under v2 remain stable."""

import pytest
from tests.unit.test_contract_names import fields
from tests.unit.test_price_band_ranking import HEADING, pages

from omniocr.repair.actions import rank
from omniocr.repair.diagnose import price_regions
from omniocr.repair.price_band import explicit_total_cue, reading_digest, regional_reading

LEAD = "4.1.3 合同价格（服务费用）为人民币（大写）"
WORDS = "伍万叁仟元整"
NUMBER = "（53,000.00元）（含税）"


@pytest.mark.parametrize("note", ["服务费用", "服务费", "技术服务报酬", "咨询费总额"])
@pytest.mark.parametrize("split", [True, False])
def test_service_fee_total(note, split):
    lines = [LEAD.replace("服务费用", note) + WORDS, NUMBER]
    if not split:
        lines = ["".join(lines)]
    assert explicit_total_cue(lines[0])
    f = fields(*lines)["amount"]
    assert f["normalized"] == "53000.00" and f["disposition"] == "needs_review"
    assert f["cny_check"]["status"] == "match"
    assert f["cny_check"]["raw"] == WORDS and f["raw"] == "53,000.00元"
    read = regional_reading(lines)
    assert read and read["status"] == "match" and read["role"] == "gross"


@pytest.mark.parametrize(
    "note",
    [
        "服务费首期",
        "服务费单价",
        "咨询费暂定",
        "服务费/年",
        "服务费不含税",
        "技术服务费（保证金）",
        "其他费用",
        "服务费用含预付",
    ],
)
def test_untrusted_note_is_not_a_total(note):
    line = LEAD.replace("服务费用", note) + WORDS + NUMBER
    assert not explicit_total_cue(line)
    assert fields(line)["amount"]["normalized"] is None
    assert not (regional_reading([line]) or {}).get("role")


@pytest.mark.parametrize(
    "num", ["53,000.00", "y53,000.00", "53000万元", "53.000,00元", "53,000、00元", "53000元/月"]
)
def test_unconfirmed_currency_and_scale_are_not_gross(num):
    read = regional_reading([LEAD + WORDS + "（" + num + "）（含税）"])
    assert not read or read["status"] == "region_only"


def test_both_rules_and_repair_keep_entire_conflicting_amount():
    line = LEAD + WORDS + NUMBER.replace("53,", "52,")
    f = fields(line)["amount"]
    assert f["normalized"] is None and "CNY_WORDS_MISMATCH" in f["reasons"]
    assert regional_reading([line])["status"] == "mismatch"


def test_legacy_crop_does_not_gain_a_new_reading():
    lines = [LEAD + WORDS + NUMBER]
    assert reading_digest(lines, legacy=True) != reading_digest(lines)
    assert regional_reading(lines, legacy=True) == {"status": "region_only"}
    assert regional_reading(lines)["status"] == "match"


def test_selection_and_repair_budget_prefer_whole_contract_to_payments():
    doc = pages(HEADING, "分期支付合同价格为人民币（大写）伍万元整", LEAD + WORDS)
    [choice] = price_regions(doc, {0, 1, 2}, {"0"})
    assert choice.page_index == 2 and choice.evidence["explicit_total"]
    choices = price_regions(doc, {0, 1, 2}, set())
    ordered = rank(choices, {0: 1e6, 1: 2e6, 2: 8e6})
    assert ordered[0].page_index == 2
    assert rank(choices[::-1], {0: 1e6, 1: 2e6, 2: 8e6}) == ordered
    assert all(d.page_index != 2 for d in price_regions(doc, {0, 1}, set()))
