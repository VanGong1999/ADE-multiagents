"""Signature calendar syntax and review-only imagery when readings are incomplete."""

import pytest
from tests.unit.test_contract_names import fields

from omniocr.repair.price_band import regional_reading


@pytest.mark.parametrize(
    ("literal", "suffix", "expected"),
    [
        ("２０２６．１０．１１", "。", "2026-10-11"),
        ("2026 / 3 / 29", "，签约地点：上海", "2026-03-29"),
        ("2024-02-29", "；", "2024-02-29"),
        ("2024.02.29", ".", "2024-02-29"),
        ("二〇二六年〇五月零九日", "。", "2026-05-09"),
        ("二零二四年零二月二十九日", "", "2024-02-29"),
    ],
)
def test_signed_calendar_literal_preserves_original(literal, suffix, expected):
    f = fields("签订日期：" + literal + suffix)["sign_date"]
    assert f["normalized"] == expected and f["raw"] == literal
    assert not f["critical"] and f["disposition"] == "provisional"
    assert f["evidence"][0]["text_span"][1] - f["evidence"][0]["text_span"][0] == len(literal)


@pytest.mark.parametrize(
    "text",
    [
        "2026.02.29。",
        "2026-02-28至2026-04-03。",
        "2026.03.。",
        "2026-03/12；",
        "二〇二六年〇十月零二日",
        "二〇二六年〇二月〇〇日",
        "二〇二六年〇二月零二",
        "2026.03.12.8",
        "2026/03/12，签约地点待定",
    ],
)
def test_no_completion_or_truncation(text):
    assert fields("签约日期：" + text)["sign_date"]["normalized"] is None


@pytest.mark.parametrize(
    "text", ["押金人民币（大写）伍万元整", "总价（大写）含税", "人民币 大写 税额", "合同总价人民币含税"]
)
def test_weak_cue_alone_is_insufficient(text):
    assert regional_reading([text]) is None
