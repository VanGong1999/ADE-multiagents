"""Public procurement layouts, using synthetic names and amounts."""

import pytest
from tests.unit.extraction_helpers import Builder, box, page_artifacts
from tests.unit.test_contract_names import ENV, SCHEMA, fields
from tests.unit.test_template_route import rev

from omniocr.extraction.engine import ExtractionEngine
from omniocr.extraction.providers import RulesProvider
from omniocr.operations.template_route import decide

START = "采购合同\n合同编号：XX-123456\n采购单位（甲方）：星河大学\n供货商（乙方）：甲乙科技公司\n1/2"
END = "交付条款\n甲方： 星河大学\n乙方： 甲乙科技公司\n2/2"


def test_same_party_signature_page():
    route = decide(rev(START, END))
    assert route.label == "purchase_contract" and route.pages[1].link_basis == "pagination"
    assert fields("采购单位（甲方）：星河大学")["party_a"]["normalized"] == "星河大学"


@pytest.mark.parametrize(
    "end",
    [
        END.replace("星河", "星空"),
        END.replace("甲乙科技公司", "星河大学"),
        END.replace("2/2", "1/2"),
        END + "\n其他",
        "合同编号：NEW1\n" + END,
        "购销合同\n供货商（乙方）：不同公司\n" + END,
        "1/2\n" + END,
        "交付条款\n2/2",
    ],
)
def test_page_numbers_alone_or_different_signers_are_not_a_link(end):
    assert not decide(rev(START, end)).label


def extract(lines, positions):
    doc = Builder([lines]).build()
    atoms = doc.pages[0].atoms
    for atom in [a for a in atoms if a.kind == "line"]:
        if atom.text in positions:
            atoms[atoms.index(atom)] = atom.model_copy(update={"polygon": box(*positions[atom.text])})
    out = ExtractionEngine(SCHEMA, [RulesProvider()]).run(doc, page_artifacts(doc), ENV)
    return {f["path"]: f for f in out.fields}


def test_stamp_in_other_column_cannot_become_a_name():
    row = extract(
        ["甲方（盖章）：星河大学", "与（盖章）：甲乙科技公司", "甲方：", "右栏残字"],
        {"甲方：": (20, 300, 70, 320), "右栏残字": (360, 275, 470, 340)},
    )
    assert row["party_a"]["normalized"] == "星河大学" and not row["party_a"]["alternatives"]
    assert row["party_b"]["normalized"] is None
    assert fields("乙方(盖章)：甲乙科技公司")["party_b"]["normalized"] == "甲乙科技公司"
    assert fields("甲方（盖章）：经办人")["party_a"]["normalized"] is None


def test_blank_bond_does_not_replace_price():
    row = fields(
        "合同金额（含税）：￥8,200.60",
        "人民币大写：捌仟贰佰元陆角整",
        *(["形式：，金额：人民币（大写）（￥）元（履约保证金不得超过政府采购合同金额的10%）"] * 2),
    )
    assert row["amount"]["normalized"] == "8200.60" and row["amount"]["cny_check"]["status"] == "match"
    assert row["amount"]["disposition"] == "needs_review"


def price(words="捌仟贰佰元陆角", dy=0, label="总价（元）", headers=True):
    cue = "）合同价款为（大写）： " + words
    lines = ["数量", "单价(元)", "合计(元)"] if headers else []
    result = extract(
        [*lines, "123.45", label, "8200.60", "支付方式", cue],
        {label: (12, 200, 100, 220), "8200.60": (350, 200 + dy, 457, 220 + dy)},
    )
    return result["amount"]


def test_row_total_requires_price_in_words():
    f = price()
    assert f["normalized"] == "8200.60" and f["cny_check"]["status"] == "match"
    assert f["disposition"] == "needs_review"
    assert price("玖仟元整")["cny_check"]["status"] == "mismatch"


@pytest.mark.parametrize(
    "case",
    [
        {"dy": 22},
        {"label": "不含税总价（元）"},
        {"headers": False},
        {"words": "捌仟元整每月"},
        {"words": "玖仟元整"},
    ],
)
def test_unsupported_table_totals(case):
    assert price(**case)["normalized"] is None


def test_enlarged_second_crop_includes_leading_glyphs_within_page():
    from omniocr.pipeline.runner import _extend_row_start

    crop = (120, 40, 700, 350)
    tall = (184.0, 104.0, 636.0, 286.0)
    gap = [300.0, 240.0, 340.0, 267.0]
    assert _extend_row_start(crop, tall, gap) == (66, 40, 700, 350)
    assert _extend_row_start((3, *crop[1:]), tall, gap)[0] == 0
    assert _extend_row_start(crop, (180, 240, 620, 270), gap) == crop
    assert _extend_row_start(crop, (180, 40, 280, 300), gap) == crop
    assert _extend_row_start(crop, tall, [300, 240, 340, 280])[0] == 56


def test_reference_font_has_to_match_pinned_bytes(tmp_path):
    from omniocr.intake.sandbox_worker import _reference_droid

    font = tmp_path / "DroidSansFallbackFull.ttf"
    assert _reference_droid(str(font)) is None
    font.write_bytes(bytes(4033420))
    assert _reference_droid(str(font)) is None
    assert _reference_droid("DroidSansFallbackFull.ttf") is None


def test_signatures_do_not_merge_party_names_after_normalization():
    assert decide(rev(START, END.replace("星河大学", "星 河大学"))).label is None
    assert decide(rev(START.replace("星河", "AB"), END.replace("星河", "ab"))).label is None
    assert (
        decide(rev(START.replace("星河大学", "甲乙科技公司"), END.replace("星河大学", "甲乙科技公司"))).label
        is None
    )
