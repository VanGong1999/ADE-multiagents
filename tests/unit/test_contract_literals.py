"""Contract dates and totals with nearby metadata, preserving the exact citation."""

import pytest
from tests.unit.test_contract_names import fields


@pytest.mark.parametrize(
    ("line", "raw", "expected"),
    [
        ("签订日期：2026年12月3日。", "2026年12月3日", "2026-12-03"),
        ("签订日期：2025年10月16日 签订地点：北京", "2025年10月16日", "2025-10-16"),
        ("签约日期：二〇二四年二月二十九日　签约地点：上海", "二〇二四年二月二十九日", "2024-02-29"),
        ("签署日期：二零二六年十二月一日", "二零二六年十二月一日", "2026-12-01"),
    ],
)
def test_complete_signing_date(line, raw, expected):
    f = fields(line)["sign_date"]
    assert f["raw"] == raw and f["normalized"] == expected and f["evidence"]


@pytest.mark.parametrize(
    ("line", "raw", "expected"),
    [
        ("合同总价：人民币12345.00元", "人民币12345.00元", "12345.00"),
        ("合同价款：128,000.00元整", "128,000.00元整", "128000.00"),
        ("合同金额：¥12,345.00元（含税）", "¥12,345.00元", "12345.00"),
        ("合同金额：人民币 128,000.00 元整。", "人民币 128,000.00 元整", "128000.00"),
    ],
)
def test_labeled_total(line, raw, expected):
    f = fields(line)["amount"]
    assert f["raw"] == raw and f["normalized"] == expected and f["evidence"]
    assert f["disposition"] == "needs_review"


@pytest.mark.parametrize(
    "value",
    [
        "二〇二五年二月二十九日",
        "二〇二五年十十月二日",
        "二〇二六年一月三十二日",
        "二零二六年 月 日",
        "2026年12月1日至2027年1月1日",
        "2026年12月1日（预计）",
    ],
)
def test_invalid_or_ambiguous_date(value):
    assert fields("签订日期：" + value)["sign_date"]["normalized"] is None


@pytest.mark.parametrize(
    "line",
    [
        "合同金额：金额待定",
        "合同总价：100.00元（不含税）",
        "合同总价：100.00万元",
        "合同价款：约1000元",
        "合同价款（大写）：人民币壹万元整",
        "预付合同总价：300元",
        "原合同价款：998.00元",
        "合同总价的10%：123元",
        "合同总价：100元至200元",
        "合同金额：USD100元整",
    ],
)
def test_qualified_or_ambiguous_total(line):
    assert fields(line)["amount"]["normalized"] is None


def test_ocr_brackets_do_not_hide_ambiguous_currency():
    f = fields("合同金额:人12,345.00元〈含税)")["amount"]
    assert f["normalized"] == "12345.00"
    assert f["raw"] == "人12,345.00元"
    assert f["disposition"] == "needs_review" and "LEADING_GLYPH_DROPPED" in f["reasons"]


def test_signing_place_and_stacked_totals():
    f = fields("签订日期：2026年1月1日，签订地点：北京")["sign_date"]
    assert f["normalized"] == "2026-01-01" and f["raw"] == "2026年1月1日"
    assert fields("合同价款：", "2026")["amount"]["normalized"] is None
    assert fields("合同价款：第1元")["amount"]["normalized"] is None
    assert fields("合同价款：", "12345.00元")["amount"]["normalized"] == "12345.00"


@pytest.mark.parametrize(
    ("line", "expected", "status"),
    [
        ("合同价款：123.00元（大写：壹佰贰拾叁元整）", "123.00", "match"),
        ("本合同总价为人民币3000元〈大写:贰仟元整)", None, "mismatch"),
        ("合同金额（含税）：3000元（大写：印章遮挡）", None, "unreadable"),
    ],
)
def test_inline_words_and_figures_preserve_two_spans(line, expected, status):
    value = fields(line)["amount"]
    assert value["normalized"] == expected
    assert value["disposition"] == "needs_review"
    words = value["cny_check"]
    assert words["status"] == status
    assert line[slice(*words["citation"]["text_span"])] == words["raw"]
    assert value["evidence"][0]["text_span"][1] <= words["citation"]["text_span"][0]


def test_form_stencil_and_estimate_do_not_compete_with_actual_date():
    val = fields("签订日期：年 月 日", "预计签约日期：2032年5月10日", "签订时间：", "2032年6月2日。")[
        "sign_date"
    ]
    assert val["normalized"] == "2032-06-02" and val["raw"] == "2032年6月2日"
    assert "FIELD_CONFLICT" not in val["reasons"]
    assert fields("签订日期：____年__月__日")["sign_date"]["disposition"] == "missing"
    assert (
        "FIELD_CONFLICT" in fields("签订日期：2032年5月2日", "签订日期：2032年6月2日")["sign_date"]["reasons"]
    )


def test_literal_clauses_and_stacked_currency():
    assert fields("本合同总价为人民币6230.00元整。")["amount"]["normalized"] == "6230.00"
    assert fields("合同价款：", "人民币3500元（含税）")["amount"]["normalized"] == "3500"
    assert fields("合同总金额的30%", "合同金额（含税）：1800元")["amount"]["normalized"] == "1800"
    for title in ("原合同总价", "预付合同总价", "预计合同总价", "不含税合同总价"):
        assert fields(title + "为100元")["amount"]["normalized"] is None
        assert fields(title + "（含税）：100元")["amount"]["normalized"] is None


@pytest.mark.parametrize(
    ("literal", "expected"),
    [
        ("二 〇 二 四 年 二 月 二 十 九 日", "2024-02-29"),
        ("２０２４ 年 二月 二十九日", "2024-02-29"),
        ("二〇二四年 2 月 29 日", "2024-02-29"),
        ("2 0 2 4 年 02 月 29 日", "2024-02-29"),
        ("二〇二四年十二月", "2024-12"),
    ],
)
def test_spaced_and_mixed_calendars_preserve_exact_citation(literal, expected):
    line = "签署日期：" + literal
    f = fields(line)["sign_date"]
    assert f["normalized"] == expected and f["raw"] == literal
    assert line[slice(*f["evidence"][0]["text_span"])] == literal
    if expected == "2024-12":
        assert f["disposition"] == "needs_review" and f["provenance"]["precision"] == "month"


@pytest.mark.parametrize(
    "literal",
    [
        "0000-10",
        "0000年12月",
        "2023年二月二十九日",
        "2O24年2月29日",
        "二零二四年一二月三日",
        "2024年2月29日或30日",
        "2024-02/29",
        "2024年02-29",
        "2024年02月__日",
        "20 24 年 1 2 月 1 2 日",
        "2 0 2 4-02-29",
    ],
)
def test_do_not_stitch_incomplete_or_ambiguous_dates(literal):
    assert fields("签署日期：" + literal)["sign_date"]["normalized"] is None


@pytest.mark.parametrize(
    "prefix",
    [
        "变更前合同",
        "调整前",
        "更正前的合同",
        "修订前协议",
        "修改前合同",
        "更新前合同",
        "（变更前）合同",
        "调 整 前 的 采购合同",
    ],
)
def test_prior_signing_dates_do_not_outvote_current(prefix):
    from omniocr.extraction.contract_date import date_warning

    label = prefix + "签订日期："
    prior = label + "2023年2月1日"
    current = "变更后合同签订日期：2026年5月16日"
    assert date_warning(prior) and not date_warning(current)
    assert fields(prior)["sign_date"]["normalized"] is None
    assert fields(label, "2023年2月1日")["sign_date"]["normalized"] is None
    f = fields(prior, prior, current)["sign_date"]
    assert f["normalized"] == "2026-05-16" and "FIELD_CONFLICT" not in f["reasons"]
    assert (
        "\n".join((prior, prior, current))[slice(*f["evidence"][0]["text_span"])]
        == f["raw"]
        == "2026年5月16日"
    )


def test_amendment_context_keeps_actual_date_disagreements():
    f = fields("调整前价格作废。本合同签订日期：2026年5月16日", "修订后签订日期：2026年5月18日")["sign_date"]
    assert f["disposition"] == "needs_review" and "FIELD_CONFLICT" in f["reasons"]
