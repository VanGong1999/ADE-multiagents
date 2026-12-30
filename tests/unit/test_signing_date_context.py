"""Printed dates only support the signing date in an unqualified signing slot."""

import pytest
from tests.unit.extraction_helpers import Builder, Table, page_artifacts
from tests.unit.test_contract_names import SCHEMA, fields

from omniocr.extraction.grounding import GroundingContext, ground
from omniocr.extraction.parse import Proposal

DAY = "2024-02-29"


def proposal(*lines, atom="p0-l0", value=DAY):
    rev = Builder([list(lines)]).build()
    ctx = GroundingContext.build(rev, page_artifacts(rev), SCHEMA)
    return ground(
        Proposal("model", 0, "sign_date", "sign_date", None, value, (atom,), None),
        SCHEMA.by_path()["sign_date"],
        ctx,
    )


@pytest.mark.parametrize(
    "label",
    [
        "原合同的签订日期",
        "原合同：签订日期",
        "原合同约定的签订日期",
        "原协议（签署日期",
        "原协议签署日期",
        "原采购合同签订日期",
        "预计合同签约日期",
        "拟定签订日期",
        "计划的签署日期",
        "上次签订日期",
        "原 合 同 签 订 日 期",
        "签约日期（预计）",
        "预计本合同签署日期",
        "Original Contract Date",
        "Planned Signing Date",
        "Effective Date",
        "服务期限",
        "到期日期",
        "开票日期",
    ],
)
def test_other_dates_do_not_support_signing(label):
    line = label + "：" + DAY
    assert fields(line)["sign_date"]["normalized"] is None
    assert not proposal(line).supported
    assert not proposal(label + "：", DAY, atom="p0-l1").supported


@pytest.mark.parametrize(
    "value",
    [
        DAY + "至2026-08-21",
        DAY + "（预计）",
        DAY + "之前",
        DAY + "或2024-03-01",
        DAY + "~2024-04-01",
        DAY + " (estimated)",
        DAY + " / 2024-03-01",
        "预计" + DAY,
        "不晚于" + DAY,
        "原合同日期为" + DAY,
        DAY + "，签订地点：北京（暂定）",
        DAY + "，签约地点：北京，另定日期2025-01-02",
    ],
)
def test_model_may_not_crop_signing_context(value):
    line = "签署日期：" + value
    assert fields(line)["sign_date"]["normalized"] is None
    assert not proposal(line).supported
    assert not proposal("签署日期：", value, atom="p0-l1").supported


@pytest.mark.parametrize("literal", ["2024-02-29", "2024/2/29", "２０２４．２．２９", "2024年2月29日"])
@pytest.mark.parametrize("tail", ["，签约地点：苏州", " 签订地点: 北京", "。"])
def test_numeric_signing_date_with_place_keeps_exact_span(literal, tail):
    line = "本合同签订日期：" + literal + tail
    for lines, aid in [((line,), "p0-l0"), (("签订日期：", literal + tail), "p0-l1")]:
        f = fields(*lines)["sign_date"]
        assert f["raw"] == literal and f["normalized"] == DAY
        ev = f["evidence"][0]
        word = len(lines) == 2 and tail.startswith(" ")
        assert ev["atom_id"] == (aid + "-w0" if word else aid)
        assert ev["granularity"] == ("word" if word else "line")
        assert "\n".join(lines)[slice(*ev["text_span"])] == literal
        assert proposal(*lines, atom=aid, value=literal).supported


def test_only_current_date_survives_and_month_is_never_extended():
    f = fields("原合同的签订日期：2023-01-02", "签署日期：2024-02-29。")["sign_date"]
    assert f["normalized"] == DAY and not f["alternatives"]
    assert not proposal("签订日期：2024-02-29", value="2024-02").supported
    assert fields("签订日期：2024-02")["sign_date"]["normalized"] == "2024-02"


def test_unrelated_table_header_is_not_a_date_label():
    atom = "p0-t0-r1c0-l0"
    assert proposal(Table([["签订日期"], [DAY]]), atom=atom).supported
    for label in ["付款日", "原合同的签订日期", "签约日期（计划）"]:
        assert not proposal(Table([[label], [DAY]]), atom=atom).supported


def test_separator_variant_preserves_source_and_requires_review():
    row = fields("签订日期：024.2.29", "签订日期：2024、2.29")["sign_date"]
    assert row["normalized"] == DAY and row["raw"] == "2024、2.29"
    assert row["disposition"] == "needs_review" and row["evidence"]
    assert {"DATE_SEPARATOR_VARIANT", "FIELD_CONFLICT"} <= set(row["reasons"])
    assert any(a["raw"] == "024.2.29" for a in row["alternatives"])
    for conventional in ["2024.2.29", "2024.2.28"]:
        preferred = fields("签订日期：2024、2.29", "签订日期：" + conventional)["sign_date"]
        assert preferred["raw"] == conventional


@pytest.mark.parametrize(
    "value", ["2023、2.29", "024、2.29", "2024、2", "2024、2、29", "2024、2.29至2025.2.28"]
)
def test_separator_variant_does_not_complete_or_guess_dates(value):
    assert fields("签订日期：" + value)["sign_date"]["normalized"] is None
