"""Whole yuan split at a thousands group should give a hint, never a selectable amount."""

from copy import deepcopy

import pytest
from tests.unit.test_amount_pair import IDS, sample
from tests.unit.test_contract_names import fields

from omniocr.extraction.grouped_price import grouped_whole_hint
from omniocr.review.amount_pair import amount_pair
from omniocr.review.clues import attach_price_hints, page_clues

LABEL = "2.4 合同价格为人民币（大写）陆万柒仟捌佰玖拾元整（￥"
END = "）（含税），其中不含税价格人民币伍万"


@pytest.mark.parametrize("position", [1, 3, 4, 5])
@pytest.mark.parametrize("digits", ["67,890", "67，890"])
def test_integer_only_on_review_page(position, digits):
    left, right = LABEL + digits[:position], digits[position:] + END
    doc = sample(left, right)
    (clue,) = page_clues(doc, "amount")
    assert clue["split_check"] and clue["context_atom"] == "a"
    hits = deepcopy(doc["document"]["pages"][0]["atoms"])
    attach_price_hints(doc, hits)
    assert hits[0]["split_check"] == {
        "head": "￥" + digits[:position],
        "tail": digits[position:],
        "computed": "67890.00",
        "words": "陆万柒仟捌佰玖拾元整",
        "next_atom": "b",
        "status": "match",
    }
    assert amount_pair(doc, IDS, None) is None
    assert fields(left, right)["amount"]["normalized"] is None


def test_disagreeing_digits_remain_visible():
    hint = grouped_whole_hint(LABEL + "67,8", "99元" + END)
    assert hint and hint["status"] == "mismatch" and hint["tail"] == "99"


@pytest.mark.parametrize(
    ("left", "right"),
    [
        (LABEL.replace("合同价格", "首付款"), "890" + END),
        (LABEL.replace("元整", "元壹角"), "890" + END),
        (LABEL.replace("万", "萬"), "890" + END),
        (LABEL.replace("￥", ""), "890" + END),
        (LABEL, "89" + END),
        (LABEL, "890.1" + END),
        (LABEL, "8901" + END),
        (LABEL, "890" + END + "另付"),
        (LABEL, "890" + END.replace("（含税）", "（不含税）")),
        (LABEL, "890）（含税）"),
    ],
)
def test_no_ambiguous_hints(left, right):
    assert grouped_whole_hint(left + "67,", right) is None


@pytest.mark.parametrize("problem", ["column", "parent", "missing", "changed", "derived"])
def test_same_observed_block_required(problem):
    doc = sample(LABEL + "67,8", "90" + END)
    lines = doc["document"]["pages"][0]["atoms"]
    if problem == "column":
        lines[1]["polygon"] = [[x + 640, y] for x, y in lines[1]["polygon"]]
    if problem == "parent":
        lines[1]["parent_id"] = "elsewhere"
    if problem == "derived":
        lines[0]["localization"] = "approximate"
    hits = deepcopy(lines)
    if problem == "missing":
        hits.pop()
    if problem == "changed":
        hits[1]["text"] = "99" + END
    attach_price_hints(doc, hits)
    assert "split_check" not in hits[0]
