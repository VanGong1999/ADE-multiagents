"""Exact spans on signing forms, dates from the wrong role and cropped rereads."""

import pytest
from tests.unit.test_contract_names import fields

from omniocr.repair.date_band import date_cue, regional_date


@pytest.mark.parametrize(
    ("prefix", "raw", "suffix", "value"),
    [
        ("合同签 订 日 期：", "2024年 02 月29日", "（盖章）", "2024-02-29"),
        ("签 约 时 间（年/月/日）：", "2026年5月9日", "（签字或盖章）", "2026-05-09"),
        ("签署日期(YYYY-MM-DD):", "2026-03-01", "(签章)", "2026-03-01"),
        ("本合同签订日期：", "２０２５／０２／０４", "（签字）", "2025-02-04"),
        ("协议签署时间：", "2026年3月", "（盖章）", "2026-03"),
        ("签  约  日期：", "二〇二四年二月二十九日", "（签字盖章）。", "2024-02-29"),
    ],
)
def test_date_span(prefix, raw, suffix, value):
    line = prefix + raw + suffix
    f = fields(line)["sign_date"]
    assert f["raw"] == raw and f["normalized"] == value
    assert f["evidence"][0]["text_span"] == [len(prefix), len(prefix + raw)]
    read = regional_date([line])
    assert read["normalized"] == value and read["raw"] == raw
    assert read["status"] == ("day" if len(value) == 10 else "month")


@pytest.mark.parametrize(
    "role",
    [
        "原合同",
        "上期协议",
        "计划合同",
        "预计采购合同",
        "旧协议的",
        "前次合同",
        "参考合同",
        "上一份合同",
        "暂定协议",
        "拟合同",
        "最迟",
        "原技术合同",
    ],
)
def test_other_signings(role):
    line = role + "签 署 日 期：2024年2月16日"
    assert fields(line)["sign_date"]["normalized"] is None
    assert not date_cue(line)
    assert regional_date([line]) == {"status": "image"}


@pytest.mark.parametrize(
    "tail",
    [
        "2025年2月29日",
        "2024年13月",
        "2026年 0 2 月 0 1 日",
        "2024年1月1日至2024年2月2日",
        "2024-05-08（签字日期待定）",
        "2025年4月3日（印章不清）",
        "2025年4月3日（盖章）另行确认",
        "_2026_年_01_月_3_日",
        "2026年2月10日（拟）",
        "2026年2月10日 交付日期：2026年2月12日",
    ],
)
def test_no_date_completion(tail):
    line = "签约日期：" + tail
    assert fields(line)["sign_date"]["normalized"] is None
    assert regional_date([line]) == {"status": "image"}


@pytest.mark.parametrize(
    ("lines", "state"),
    [
        (["签署时间：", "2024-12-06"], "day"),
        (["签订日期：2026/04", "合同编号：ABC"], "month"),
        (["签署日期：2026-01-02", "签约日期：2026-01-02"], "multiple"),
        (["签订日期：2025年3月4日", "生效：2025年3月5日"], "multiple"),
        (["签约日期：", "交付日期：2025年3月5日"], "image"),
        (["2026年10月2日"], "image"),
        (["签订时间：" + ("0" * 520)], "image"),
        (["签署日期：2026/09/08"] * 33, "image"),
    ],
)
def test_crop_disambiguation(lines, state):
    result = regional_date(lines)
    assert result["status"] == state
    if state in ("image", "multiple"):
        assert set(result) == {"status"}
