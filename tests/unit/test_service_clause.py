"""Paired CNY contract clauses. Never digit-complete a line or infer a Chinese unit."""

import pytest
from tests.unit.test_contract_names import fields

from omniocr.engines import paddle_mobile

HEAD = "4.1.2本合同价格为人民币（大写）壹万贰仟元整"
TAIL = "（￥12，000.00）（含税），该合同价格包括但不限于乙方提供咨询服务"
FAULT = HEAD.replace("仟", "任")


def test_printed_service_price_remains_reviewable_and_cites_both_lines():
    amount = fields(HEAD, TAIL)["amount"]
    assert amount["normalized"] == "12000.00" and amount["raw"] == "￥12，000.00"
    assert amount["disposition"] == "needs_review"
    assert amount["cny_check"]["status"] == "match"
    assert amount["cny_check"]["raw"] == "壹万贰仟元整"
    assert amount["cny_check"]["citation"]["atom_id"] != amount["evidence"][0]["atom_id"]


@pytest.mark.parametrize(
    "head,tail",
    [
        (FAULT, TAIL),
        (HEAD, TAIL.replace("含税", "不含税")),
        (HEAD, TAIL.replace("12", "13")),
        (HEAD + "（￥1", TAIL[3:]),
        (HEAD, TAIL + "，另计税费"),
        (HEAD, TAIL + "预付款"),
        (HEAD.replace("本合同", "暂定合同"), TAIL),
        (HEAD, TAIL.replace("包括", "不包括")),
        (HEAD, TAIL.replace("包括但不限于", "应扣除")),
    ],
)
def test_do_not_complete_or_release_ambiguous_service_price(head, tail):
    assert fields(head, tail)["amount"]["normalized"] is None


def test_single_unknown_requires_three_exact_visual_observations():
    choose = paddle_mobile.service_price_reading
    assert choose(FAULT, [FAULT, HEAD, HEAD, FAULT, HEAD]) == HEAD
    assert choose(FAULT, [FAULT, HEAD, HEAD, FAULT, FAULT]) is None
    assert choose(FAULT, [HEAD] * 3 + [FAULT, HEAD.replace("仟", "佰")]) is None
    assert choose(FAULT, [HEAD] * 4 + [HEAD.replace("贰", "叁")]) is None
    assert choose(FAULT, [HEAD.replace("4.1", "4.2")] * 5) is None
    assert choose(FAULT.replace("本合同", "原合同"), [HEAD.replace("本合同", "原合同")] * 5) is None
    assert choose(FAULT.replace("任", "伪"), [HEAD] * 5) is None
    assert choose(HEAD, [HEAD] * 5) is None
    assert choose(FAULT + "（￥1", [HEAD + "（￥2"] * 5) is None
