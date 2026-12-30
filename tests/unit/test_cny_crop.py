import pytest

from omniocr.engines.paddle_mobile import amount_crop, select_amount_crop

WORDS = "壹万贰任元整"
LINE = "服务费人民币" + WORDS + "（￥12000元）"


def crop(text=LINE):
    return amount_crop(text, [i for i in range(1, len(text) + 1)], len(text) * 40)


def test_crop_covers_only_written_words_and_preserves_all_other_text():
    region = crop()
    assert region is not None
    assert region == (6, 12, 240, 480)
    correct = "壹万贰仟元整"
    assert select_amount_crop(LINE, region, [correct] * 3 + [WORDS]) == LINE.replace("任", "仟")
    assert select_amount_crop(LINE, region, [correct] * 2 + [WORDS] * 2) is None
    for changed in ("壹万贰佰元整", "壹万叁仟元整", "", "壹万贰仟元整（"):
        assert select_amount_crop(LINE, region, [correct] * 3 + [changed]) is None
    # A conflicting Arabic amount cannot steer character recognition.
    wrong = LINE.replace("12000", "14000")
    assert select_amount_crop(wrong, region, [correct] * 4) == wrong.replace("任", "仟")


@pytest.mark.parametrize(
    "text",
    [
        LINE.replace("任", "仟"),
        LINE.replace("任", "甲"),
        LINE.replace("任", "任任"),
        LINE.replace("人民币", "责任人"),
        LINE.replace("元整", "万元整"),
        LINE + LINE,
        LINE.replace("￥", "$"),
        LINE.replace("贰", "零"),
    ],
)
def test_no_guess_for_ineligible_word_or_context(text):
    assert crop(text) is None


def test_repeated_ctc_steps_blanks_and_unaligned_output():
    ids = [j for i in range(1, len(LINE) + 1) for j in (0, i, i, 0)]
    assert amount_crop(LINE, ids, len(LINE) * 40) == (6, 12, 235, 475)
    assert amount_crop(LINE, ids + [1], len(LINE) * 40) is None
    assert amount_crop(LINE, [0] * 200, 500) is None
    assert amount_crop(LINE, ids, 200) is None


@pytest.mark.parametrize(
    ("source", "read"),
    [
        ("咨询服务费民币", "咨询服务费用人民币"),
        ("其中不含税额为民币", "其中不含税金额为人民币"),
        ("付原合同价款，即币", "支付原合同价款，即人民币"),
        ("技术服务费民币", "技术服务费人民币"),
    ],
)
def test_prefix_rereads_keep_complete_original_amount(source, read):
    from omniocr.engines.paddle_mobile import select_currency_line

    tail = "壹万贰仟元整（￥12000元）"
    original, seen = source + tail, read + tail
    assert select_currency_line(original, [seen, seen]) == seen
    assert select_currency_line(original, [original, seen]) is None
    assert select_currency_line(original[:-1] + ")", [seen, seen]) == seen
    assert select_currency_line(original + "(税)", [seen + "（税）"] * 2) is None
    for changed in (
        seen.replace("12", "13"),
        seen.replace("贰", "叁"),
        "预付" + seen,
        seen + "。",
        seen.replace("仟", "任"),
    ):
        assert select_currency_line(original, [changed, changed]) is None


def test_never_insert_tax_qualifier_or_monetary_units():
    from omniocr.engines.paddle_mobile import select_currency_line

    tail = "陆仟元整（￥6000元）"
    for a, b in [
        ("含税金额民币", "不含税金额人民币"),
        ("合同民币", "合同总价人民币"),
        ("费民币", "费美元人民币"),
        ("款币", "尾款人民币"),
        ("港币", "港人民币"),
    ]:
        assert select_currency_line(a + tail, [b + tail] * 2) is None
