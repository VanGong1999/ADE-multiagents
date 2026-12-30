"""Only whole observed lines can restore dropped labels on a lump sum."""

import pytest

from omniocr.engines.paddle_mobile import select_lump_label

FULL = "本协议费用总额为包干价人民币_12300.00元（含税），（大写_壹万贰仟"
DAMAGED = "本协议费总额为包价币_12300.00元（含税），（写_壹万贰仟"


@pytest.mark.parametrize("original", [DAMAGED, DAMAGED.replace("币", "民币"), FULL.replace("大写", "写")])
def test_recover_only_agreed_original_crop(original):
    assert select_lump_label(original, [FULL, FULL]) == FULL
    assert select_lump_label(original, [FULL]) is None
    assert select_lump_label(original, [FULL, original]) is None
    assert select_lump_label(FULL, [FULL, FULL]) is None


@pytest.mark.parametrize(
    "old,new",
    [
        ("12300", "12301"),
        ("壹万", "贰万"),
        ("仟", "任"),
        ("含税", "不含税"),
        ("协议", "合同"),
        ("，", ""),
        ("包干价", "固定价"),
        ("元", "万元"),
        ("_", ""),
        ("费用总额", "费用限额"),
    ],
)
def test_no_changes_to_role_amount_or_punctuation(old, new):
    other = FULL.replace(old, new)
    assert select_lump_label(DAMAGED, [other, other]) is None


@pytest.mark.parametrize("prefix", ["暂定", "原合同", "分期", "预付", "不含税"])
def test_no_qualified_totals(prefix):
    assert select_lump_label(prefix + DAMAGED, [prefix + FULL] * 2) is None


@pytest.mark.parametrize("other", [FULL.replace("写_", "写"), FULL.replace("_", "")])
def test_retain_the_observed_padding_when_second_view_omits_it(other):
    assert select_lump_label(DAMAGED, [FULL, other]) == FULL
    assert select_lump_label(DAMAGED, [other, FULL]) == FULL
    assert select_lump_label(DAMAGED, [other, other]) is None


@pytest.mark.parametrize(
    "other",
    [
        FULL.replace("_12300", "1_2300"),
        FULL.replace("12300", "12309"),
        FULL.replace("含税", "不含税"),
        FULL.replace("仟", "任"),
        FULL.replace("写_", "写："),
        FULL.replace("壹万", "壹_万"),
        FULL.replace("_12300", "__12300"),
    ],
)
def test_padding_does_not_hide_substantive_disagreement(other):
    assert select_lump_label(DAMAGED, [FULL, other]) is None
