import json

import pytest
from tests.unit.test_extraction import ENV

from omniocr.extraction.engine import ExtractionEngine
from omniocr.extraction.providers import RulesProvider, ScriptedTextLLM
from omniocr.extraction.synthetic import Builder, Table, page_artifacts
from omniocr.schema.compiler import compile_schema
from omniocr.schema.templates import TEMPLATES


def extract(lines, provider=None):
    rev = Builder([lines]).build()
    output = ExtractionEngine(
        compile_schema(TEMPLATES["purchase_receipt"]), [provider or RulesProvider()]
    ).run(rev, page_artifacts(rev), ENV)
    return {f["name"]: f for f in output.fields}


def purchase(price="50.00", rate="6%", tax="6.00", total="106.00"):
    return [
        "商户：测试商户",
        "Address: 100 Park Avenue Suite 380",
        Table([["品名", "数量", "单价", "行金额"], ["键盘", "2", price, "100.00"]]),
        "Subtotal: 100.00",
        f"Tax Rate: {rate}",
        f"Tax: {tax}",
        f"Total: {total}",
    ]


def test_complete_receipt():
    fields = extract(purchase())
    assert fields["address"]["normalized"].endswith("Suite 380")
    for path, val in {
        "subtotal": "100.00",
        "tax_amount": "6.00",
        "tax_rate": "6%",
        "total": "106.00",
        "line_items[0].amount": "100.00",
    }.items():
        f = fields[path]
        assert f["normalized"] == val, (path, f)
        assert f["evidence"] and f["disposition"] != "accepted"
    assert fields["total"]["derivation"]["computed"] == "106.00"
    assert fields["tax_amount"]["derivation"]["kind"] == "percent"


@pytest.mark.parametrize(
    ("kw", "key"),
    [
        ({"price": "30.00"}, "line_items[0].amount"),
        ({"tax": "8.00"}, "tax_amount"),
        ({"rate": "6.00"}, "tax_rate"),
        ({"total": "100.00"}, "total"),
    ],
)
def test_conflict_keeps_original(kw, key):
    f = extract(purchase(**kw))[key]
    assert f["raw"] and f["evidence"] and f["normalized"] is None
    assert f["disposition"] == "needs_review" and "RECEIPT_HOLD" in f["reasons"]


def test_no_tax_from_tax_rate_or_proposal_from_unrelated_line():
    f = extract(["Tax Rate: 6%", "Subtotal: 100.00"])
    assert f["tax_amount"]["raw"] is None and f["total"]["raw"] is None


@pytest.mark.parametrize(("value", "line"), [("100.00", "p0-l0"), ("100.00", "p0-l2"), ("106.00", "p0-l9")])
def test_model_wrong_assignment(value, line):
    provider = ScriptedTextLLM(
        lambda *_: json.dumps({"fields": [{"path": "total", "value": value, "atoms": [line]}]}).encode()
    )
    f = extract(["小计：100.00", "税额：6.00", "含税合计：106.00"], provider)["total"]
    assert f["normalized"] is None and not f["evidence"]


def test_adjustment_and_missing_total_never_guessed():
    f = extract([*purchase(), "折扣：0.00"])
    assert "RECEIPT_ADJUSTMENT" in f["total"]["reasons"] and "derivation" not in f["total"]
    missing = extract(purchase()[:-1])["total"]
    assert missing["raw"] is None and missing["normalized"] is None and missing["disposition"] == "missing"


@pytest.mark.parametrize(
    "path,raw,line",
    [
        ("address", "100 Park Avenue", "Address: 100 Park Avenue Suite 380"),
        ("tax_amount", "6", "Tax Rate: 6%"),
        ("tax_amount", "6", "Tax: 6%"),
        ("tax_amount", "6", "IncomeTax: 6"),
        ("total", "106.00", "Subtotal: 106.00"),
    ],
)
def test_model_must_cite_full_value_and_complete_label(path, raw, line):
    proposal = {"fields": [{"path": path, "value": raw, "atoms": ["p0-l0"]}]}
    f = extract([line], ScriptedTextLLM(lambda *_: json.dumps(proposal).encode()))[path]
    assert f["normalized"] is None


def test_duplicate_items_and_reordered_columns_are_preserved():
    lines = purchase()
    lines[2] = Table(
        [["品名", "行金额", "单价", "数量"], ["鼠标", "50.00", "25.00", "2"], ["鼠标", "50.00", "25.00", "2"]]
    )
    fields = extract(lines)
    rows = [fields[f"line_items[{i}].amount"] for i in (0, 1)]
    assert [f["normalized"] for f in rows] == ["50.00", "50.00"]
    assert rows[0]["item"]["rows"] != rows[1]["item"]["rows"]
    assert fields["subtotal"]["normalized"] == "100.00"


def test_traditional_merchant_label_does_not_steal_address_or_change_original() -> None:
    fields = extract(["商戶地址：中山路七號", "商戶名稱：東海商行", "小计：100.00"])
    assert fields["merchant"]["raw"] == "東海商行"
    assert fields["address"]["raw"] == "中山路七號"
    assert extract(["商戶地址：幸福路"])["merchant"]["raw"] is None
    assert extract(["商戶：廣州電子"])["merchant"]["raw"] == "廣州電子"


@pytest.mark.parametrize(
    "raw,unit",
    [
        ("350.00", None),
        ("¥350.00", None),
        ("$350.00", None),
        ("USD 350.00", None),
        ("350.00元", "CNY"),
        ("CNY 350.00", "CNY"),
        ("人民币350.00", "CNY"),
    ],
)
def test_receipt_currency_requires_explicit_evidence(raw, unit):
    fields = extract(["RECEIPT", "Item 3", "Total " + raw])
    total = fields["total"]
    assert total["raw"] == raw and total["evidence"] and total["unit"] == unit
    assert total["normalized"] is None and "RECEIPT_HOLD" in total["reasons"]
    assert ("RECEIPT_CURRENCY_UNVERIFIED" in total["reasons"]) == (unit is None)
    assert fields["subtotal"]["unit"] is None


@pytest.mark.parametrize("label", ["TaxRate", "TAXRATE"])
def test_joined_tax_rate_label_is_not_a_tax_amount(label):
    fields = extract([label + ": 6%"])
    assert fields["tax_rate"]["raw"] == "6%"
    assert fields["tax_amount"]["raw"] is None
