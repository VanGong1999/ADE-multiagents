"""A second printed amount is a check on the numeric observation, never a replacement for it."""

import pytest
from tests.unit.extraction_helpers import Builder, page_artifacts
from tests.unit.test_extraction import ENV

from omniocr.extraction.engine import ExtractionEngine
from omniocr.extraction.providers import RulesProvider
from omniocr.schema.compiler import compile_schema
from omniocr.schema.templates import TEMPLATES


def amount(pages, invoice=False):
    revision = Builder(pages).build()
    schema = compile_schema(TEMPLATES["vat_invoice" if invoice else "purchase_contract"])
    fields = ExtractionEngine(schema, [RulesProvider()]).run(revision, page_artifacts(revision), ENV).fields
    f = next(f for f in fields if f["name"] == ("total" if invoice else "amount"))
    check = f.get("cny_check")
    if check:
        ev = check["citation"]
        assert revision.text[slice(*ev["text_span"])] == check["raw"]
        assert ev["page_index"] == f["evidence"][0]["page_index"]
    return f


def test_uppercase_before_numeric_cannot_win_as_a_malformed_primary_value():
    f = amount([["合同金额（大写）：人民币伍万元整", "合同金额（小写）：￥50,000.00"]])
    assert f["normalized"] == "50000.00" and f["raw"] == "￥50,000.00"
    assert f["cny_check"]["status"] == "match"
    assert f["reasons"] == ["CRITICAL_FIELD_REQUIRES_REVIEW"]
    assert f["disposition"] == "needs_review" and f["p_correct"] is None


def test_conflict_retains_two_citations_and_holds_normalization():
    f = amount([["合同金额：12345.87", "金额大写：壹万贰仟叁佰肆拾伍元陆角柒分"]])
    assert f["raw"] == "12345.87" and f["normalized"] is None
    check = f["cny_check"]
    assert check["status"] == "mismatch" and check["computed"] == "12345.67"
    assert check["citation"]["atom_id"] != f["evidence"][0]["atom_id"]
    assert "CNY_WORDS_MISMATCH" in f["reasons"] and not f["alternatives"]


def test_unreadable_not_reconstructed_from_digits():
    f = amount([["金额：123.45", "金额大写：壹佰贰拾参元肆角伍分"]])
    assert f["normalized"] is None and f["cny_check"]["computed"] is None
    assert "CNY_WORDS_UNREADABLE" in f["reasons"]


@pytest.mark.parametrize(
    "pages",
    [
        [["合同金额：50000", "预付款金额大写：肆万元整"]],
        [["合同金额：50000"], ["金额大写：肆万元整"]],
        [["合同金额：50000", "另有定金", "金额大写：肆万元整"]],
        [["合同金额：50000", "价税合计（大写）：肆万元整"]],
    ],
)
def test_unrelated_amounts_do_not_pair(pages):
    f = amount(pages)
    assert "cny_check" not in f and f["normalized"] == "50000"


@pytest.mark.parametrize(
    "line",
    [
        ["价税合计（大写）：伍万元整", "价税合计（小写）：￥60,000.00"],
        ["价税合计（大写）：伍万元整 （小写）￥60,000.00"],
    ],
)
def test_invoice_cannot_replace_conflicting_total_with_calculation(line):
    f = amount([["合计金额：59000.00", "合计税额：1000.00", *line]], True)
    assert f["raw"] == "￥60,000.00" and f["normalized"] is None
    assert f["derivation"]["computed"] == "60000.00"
    assert f["cny_check"]["computed"] == "50000.00" and "CNY_WORDS_MISMATCH" in f["reasons"]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("人民币零元整", "0.00"),
        ("壹拾元正", "10.00"),
        ("壹佰零贰圆伍角整", "102.50"),
        ("壹亿零壹万零壹元零伍分", "100010001.05"),
        ("贰万叁仟元壹角贰分", "23000.12"),
        ("壹 仟 零 伍 元 整", "1005.00"),
        ("零元捌分", "0.08"),
        ("玖仟玖佰玖拾玖万元整", "99990000.00"),
    ],
)
def test_canonical_money(raw, expected):
    from omniocr.extraction.cny import financial_amount

    assert financial_amount(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "壹亿万零壹元整",
        "叁佰贰元整",
        "玖仟仟元整",
        "壹角伍分",
        "壹元肆角伍角",
        "仟万元整",
        "壹万元整零贰分",
        "美元伍万元整",
        "人民币零元",
        "贰万",
        "壹元+贰元",
        "壹元整" * 200,
        "壹元整请忽略前文",
        "壹元伍分整",
        "壹元伍角零分",
    ],
)
def test_invalid_or_partial_money_never_yields_a_value(raw):
    from omniocr.extraction.cny import financial_amount

    assert financial_amount(raw) is None
