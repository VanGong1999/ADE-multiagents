"""Cross-line CNY rereads require independent optical agreement and a complete printed clause."""

import pytest

from omniocr.engines.paddle_mobile import wrapped_reading, wrapped_strip
from omniocr.extraction.cny import financial_amount

HEAD = "本协议费用总额为包干价人民币_12300.00元（含税），（大写_壹万贰任"
TAIL = "叁佰元整）。"
STRIP = "大写_壹万贰仟"
TOP = [[10, 10], [910, 10], [910, 40], [10, 40]]
BOTTOM = [[10, 50], [210, 50], [210, 80], [10, 80]]


def test_rectified_strip_has_label_and_only_the_written_fragment():
    ids = list(range(1, len(HEAD) + 1))
    w = len(HEAD) * 40
    start = HEAD.index("大写")
    assert wrapped_strip(HEAD, ids, w) == (start, len(HEAD), 40 * start, w)
    for bad in [ids[1:], ids + [100], [], [0] * 200]:
        assert wrapped_strip(HEAD, bad, w) is None
    for bad in [
        HEAD.replace("任", "仟"),
        HEAD.replace("含税", "免税"),
        HEAD.replace("壹", "任"),
        HEAD.replace("贰", "零"),
    ]:
        assert wrapped_strip(bad, ids, w) is None
    assert wrapped_strip(HEAD, ids, 320) is None


@pytest.mark.parametrize("digits", ["12300.00", "99000.00"])
def test_all_four_views_required_and_printed_digits_never_choose_the_unit(digits):
    head = HEAD.replace("12300.00", digits)
    selected = wrapped_reading((head, TOP), (TAIL, BOTTOM), [STRIP] * 4)
    assert selected == head.replace("任", "仟")
    assert financial_amount(selected[-4:] + TAIL[:4]) == "12300.00"


@pytest.mark.parametrize("bad", ["", "大写_壹万贰任", "大写_壹万贰佰", "大写_壹万叁仟", "壹万贰仟"])
def test_abstain_on_other_readings(bad):
    for alternatives in ([STRIP] * 3 + [bad], [bad] * 4, [STRIP] * 3):
        assert wrapped_reading((HEAD, TOP), (TAIL, BOTTOM), alternatives) is None


@pytest.mark.parametrize(
    "head,tail,poly",
    [
        (HEAD, "叁佰_元整）。", BOTTOM),
        (HEAD, "叁佰万元整）。", BOTTOM),
        (HEAD, "叁佰元整），另收费用。", BOTTOM),
        (HEAD, "叁佰元整）。", [[950, 50], [1100, 50], [1100, 80], [950, 80]]),
        (HEAD, TAIL, [[10, 170], [210, 170], [210, 200], [10, 200]]),
        (HEAD, TAIL, TOP),
        ("暂定" + HEAD, TAIL, BOTTOM),
        (HEAD.replace("含税", "不含税"), TAIL, BOTTOM),
        (HEAD.replace("费用总额", "费用限额"), TAIL, BOTTOM),
    ],
)
def test_no_guess_on_qualification_missing_letters_or_unrelated_line(head, tail, poly):
    assert wrapped_reading((head, TOP), (tail, poly), [STRIP] * 4) is None
