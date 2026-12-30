from tests.relations.helpers import HEADER, body, line, rev, table
from tests.unit.test_extraction import ENV, INVOICE, page_artifacts

from omniocr.extraction.engine import ExtractionEngine
from omniocr.extraction.providers import RulesProvider


def extract(first="100.00", unit="元", label="合计金额"):
    h = [dict(c, text="项目名称" if c["text"] == "名称" else c["text"].replace("元", unit)) for c in HEADER]
    data = body(2, 2)
    data[2]["text"] = first
    d = rev(
        [
            [
                *table(0, 0, 50, 140, [60, 240, 120, 120], h + data),
                line(0, 6000, label + "：￥201.00", 50, 330),
                line(0, 6001, "合计税额：￥27.00", 50, 370),
                line(0, 6002, "价税合计（小写）：￥228.00", 50, 410),
            ]
        ]
    )
    return {
        f["path"]: f
        for f in ExtractionEngine(INVOICE, [RulesProvider()]).run(d, page_artifacts(d), ENV).fields
    }


def test_sum():
    f = extract()
    assert f["amount_ex_tax"]["derivation"] == {
        "kind": "sum",
        "inputs": ["line_items[0].amount", "line_items[1].amount"],
        "computed": "201.00",
    }


def test_one_cent():
    f = extract("100.01")
    assert f["amount_ex_tax"]["normalized"] == "201.00"
    assert f["amount_ex_tax"]["derivation"]["computed"] == "201.01"
    for k in ["amount_ex_tax", "total"]:
        assert "INVOICE_NET_MISMATCH" in f[k]["reasons"]
        assert f[k]["disposition"] == "needs_review"


def test_missing_cell():
    f = extract("")
    assert "derivation" not in f["amount_ex_tax"]
    assert "INVOICE_ROWS_INCOMPLETE" in f["total"]["reasons"]


def test_no_guess():
    for f in [extract(unit="万元"), extract(label="其他")]:
        assert "derivation" not in f["amount_ex_tax"]
        assert "INVOICE_NET_MISMATCH" not in f["total"]["reasons"]


def test_hidden_or_revised_input_withholds_comparison():
    from omniocr.exports.projection import redact
    from omniocr.extraction.calculations import prune_calculations

    f = extract("100.01")
    amount = f["line_items[0].amount"]
    atom = {"page_index": 0, "kind": "stamp", "atom_id": amount["evidence"][0]["atom_id"]}
    bundle = {
        "fields": list(f.values()),
        "document": {"text": "", "pages": [{"page_index": 0, "atoms": [atom]}]},
    }
    out, _ = redact(bundle, frozenset({"stamp"}))
    net = next(field for field in out["fields"] if field["path"] == "amount_ex_tax")
    assert net["normalized"] == "201.00" and "derivation" not in net
    assert f["amount_ex_tax"]["derivation"]["computed"] == "201.01"
    amount["review"] = {"decision": "correct"}
    prune_calculations(list(f.values()))
    assert "derivation" not in f["amount_ex_tax"]


def test_quantity_hint_only_cites_the_split_line_in_the_quantity_column():
    from tests.unit.extraction_helpers import Builder, Table

    doc = Builder([[Table([["项目名称", "数量", "金额"], ["设备", "7d) 7", "9d) 9"]])]]).build()
    page = doc.pages[0]
    atoms = []
    for a in page.atoms:
        if a.kind == "cell" and a.attributes["row"] == 1 and a.attributes["col"] in (1, 2):
            value = "7" if a.attributes["col"] == 1 else "9"
            a = a.model_copy(update={"attributes": {**a.attributes, "measured_integer": value}})
        if a.kind == "line" and a.text in ("7d) 7", "9d) 9"):
            start, end = a.text_span
            atoms.append(a.model_copy(update={"text": a.text[:3], "text_span": (start, start + 3)}))
            a = a.model_copy(
                update={
                    "atom_id": a.atom_id + "-word",
                    "text": a.text[-1],
                    "text_span": (end - 1, end),
                    "attributes": {"split_from": "row", "split_by": "word_boxes"},
                    "reading_order": a.reading_order + 1,
                }
            )
        atoms.append(a)
    doc = doc.model_copy(update={"pages": [page.model_copy(update={"atoms": atoms})]})
    out = ExtractionEngine(INVOICE, [RulesProvider()]).run(doc, page_artifacts(doc), ENV)
    fields = {f["path"]: f for f in out.fields}
    qty = fields["line_items[0].quantity"]
    assert qty["normalized"] == "7" and qty["disposition"] == "needs_review"
    assert "INVOICE_QUANTITY_OVERLAP" in qty["reasons"]
    assert qty["evidence"][0]["atom_id"].endswith("-word")
    assert fields["line_items[0].amount"]["normalized"] is None
