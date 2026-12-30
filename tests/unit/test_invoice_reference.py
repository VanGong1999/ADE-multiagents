"""Invoice references cannot identify the invoice being processed."""

import pytest
from tests.unit.test_extraction import ENV, _by, _engine, _reply

from omniocr.extraction.providers import RulesProvider, ScriptedTextLLM
from omniocr.extraction.synthetic import Builder, page_artifacts


def extract(*lines, model=None):
    rev = Builder([list(lines)]).build()
    providers = [RulesProvider()] if model is None else [model]
    return _by(_engine(*providers).run(rev, page_artifacts(rev), ENV).fields)


@pytest.mark.parametrize(
    "label,old,new,path",
    [
        ("原发票号码", "00123456", "00987654", "invoice_no"),
        ("对应蓝字发票号码", "00123456", "00987654", "invoice_no"),
        ("被红冲发票代码", "012345678901", "012345678902", "invoice_code"),
        ("原发票开票日期", "2024-02-29", "2025-03-01", "issue_date"),
    ],
)
def test_reference_cannot_outvote_the_current_invoice(label, old, new, path):
    current = {"invoice_no": "发票号码", "invoice_code": "发票代码", "issue_date": "开票日期"}[path]
    row = extract(label + "：" + old, label + "：" + old, current + "：" + new)[path]
    assert row["normalized"] == new
    assert "INVOICE_REFERENCE" in row["reasons"]
    assert row["disposition"] == "needs_review"
    assert row["alternatives"][0]["value"] == old
    assert row["evidence"][0]["atom_id"].startswith("p0-l2")


@pytest.mark.parametrize(
    "lines",
    [
        ["原发票号码：00123456"],
        ["原 蓝 字 发票号码：", "00123456"],
        ["作废发票号码：00123456"],
        ["发票号码：00123456（作废联）"],
        ["发票号码（原票）：00123456"],
    ],
)
def test_reference_without_current_invoice_stays_empty_even_for_cropped_model_quote(lines):
    def respond(prompt, ch, focus):
        return _reply({"path": "invoice_no", "value": "00123456", "atoms": [f"p0-l{len(lines) - 1}"]})

    for model in (None, ScriptedTextLLM(respond)):
        row = extract(*lines, model=model)["invoice_no"]
        assert row["normalized"] is None and row["raw"] is None
        assert not row["sources"]
        assert "INVOICE_REFERENCE" in row["reasons"]


def test_voided_copy_is_not_a_vote_for_the_current_number():
    def respond(prompt, ch, focus):
        return _reply({"path": "invoice_no", "value": "87654321", "atoms": ["p0-l1"]})

    rev = Builder([["发票号码：12345678", "发票号码：87654321（作废联）"]]).build()
    out = _engine(RulesProvider(), ScriptedTextLLM(respond)).run(rev, page_artifacts(rev), ENV)
    row = _by(out.fields)["invoice_no"]
    assert row["normalized"] == "12345678"
    assert row["sources"] == ["rules"]
    assert {"INVOICE_REFERENCE", "FIELD_CONFLICT"} <= set(row["reasons"])
    assert "87654321" in {a["value"] for a in row["alternatives"]}


@pytest.mark.parametrize(
    "text", ["发票号码：12345678 原发票号码：87654321", "原发票号码：87654321 本次发票号码：12345678"]
)
def test_same_line_reference_is_scoped(text):
    row = extract(text)["invoice_no"]
    assert row["normalized"] == "12345678"
    assert row["alternatives"][0]["value"] == "87654321"


def test_current_red_invoice_still_has_its_own_number():
    row = extract("红字发票号码：00123456")["invoice_no"]
    assert row["normalized"] == "00123456"
    assert "INVOICE_REFERENCE" not in row["reasons"]


def test_reference_scope_can_cover_a_group_of_identifiers():
    rows = extract("对应蓝字发票代码：012345678901 发票号码：87654321 开票日期：2024-02-29")
    for path in ("invoice_code", "invoice_no", "issue_date"):
        assert rows[path]["normalized"] is None and not rows[path]["evidence"]
        assert "INVOICE_REFERENCE" in rows[path]["reasons"]


def test_explicit_current_slot_resets_reference_scope():
    row = extract("原发票代码：012345678901 本次发票号码：00123456")["invoice_no"]
    assert row["normalized"] == "00123456"


def test_manual_entry_never_inherits_a_referenced_invoice_citation():
    from omniocr.review.handoff import _corrected_evidence

    row = extract("原发票号码：87654321", "发票号码：12345678", "发票号码：23456789")["invoice_no"]
    row["review"] = {"source_normalized": row["normalized"], "source_evidence": row["evidence"]}
    assert row["normalized"] == "12345678"
    assert not _corrected_evidence(row, "87654321")
    assert _corrected_evidence(row, "23456789")
    for alt in row["alternatives"]:
        alt.pop("invoice_reference")
    assert not _corrected_evidence(row, "87654321")
