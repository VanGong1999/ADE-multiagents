"""A repeated value elsewhere in a long invoice cannot establish the source row."""

import pytest
from tools.check_invoice_batch import misplaced_items


@pytest.mark.parametrize("fault", ["", "page", "row", "col", "multi", "orphan"])
def test_compare_invoice_source_locations(fault):
    tables = [{"page_index": 1, "item_rows": [{"row": 2, "item": 8}]}]
    atoms, fields = [], []
    for col, key in enumerate(("name", "quantity", "amount"), 1):
        atoms.append(dict(atom_id=key, kind="cell", page_index=1, attributes=dict(row=2, col=col)))
        atoms.append(dict(atom_id=key + "-line", kind="line", page_index=1, parent_id=key))
        fields.append(dict(name=f"line_items[8].{key}", evidence=[dict(atom_id=key + "-line", page_index=1)]))
    if fault in ("row", "col"):
        atoms[-2]["attributes"][fault] += 1
    if fault == "page":
        fields[-1]["evidence"][0]["page_index"] = 0
    if fault == "multi":
        fields[-1]["evidence"] *= 2
    if fault == "orphan":
        atoms[-1]["parent_id"] = "unknown"
    report = misplaced_items(dict(document=dict(pages=[dict(atoms=atoms)]), fields=fields), tables)
    assert report == (["line_items[8].amount"] if fault else [])


@pytest.mark.parametrize(
    "fault", ["", "source_sha256", "artifact_id", "atom_id", "page_index", "polygon", "extra"]
)
def test_value_match_cannot_hide_broken_evidence(fault):
    from tests.unit.test_extraction import ENV, INVOICE_LINES, Builder, RulesProvider, _engine, page_artifacts
    from tools.check_invoice_batch import score

    rev = Builder([INVOICE_LINES]).build()
    fields = _engine(RulesProvider()).run(rev, page_artifacts(rev), ENV).fields
    number = next(f for f in fields if f["name"] == "invoice_no")
    refs = number["evidence"]
    if fault == "extra":
        refs.append(dict(refs[0], atom_id="unknown"))
    elif fault == "polygon":
        refs[0][fault] = [[1, 1], [2, 1], [2, 2], [1, 2]]
    elif fault:
        refs[0][fault] = 1 if fault == "page_index" else "other"
    result = score(dict(document=rev.model_dump(mode="json"), fields=[number]), {"invoice_no": "12345678"})
    assert result["exact"] == 1
    assert result["grounded"] == int(not fault)


def test_mixed_batch_truth_matches_templates(tmp_path):
    from tools.check_document_batch import routes, samples

    truth = samples(tmp_path, 21900)
    assert len(routes(truth)) == 12
    assert sum(map(len, truth.values())) == 166
    assert "sign_date" in truth["contract-0.pdf"]
    assert "line_items[2].unit_price" in truth["receipt-3.pdf"]


def test_mixed_scans_preserve_all_fields_and_routes(tmp_path):
    from tools.check_document_batch import mixed_scans, routes, samples

    expected = samples(tmp_path, 25100)
    scans = mixed_scans(tmp_path, 25100)
    assert {name.rsplit(".", 1)[0] + ".pdf": fields for name, fields in scans.items()} == expected
    assert sorted(routes(scans).values()) == sorted(routes(expected).values())
    magic = {"jpg": b"\xff\xd8", "tiff": b"II*\0", "pdf": b"%PDF-", "png": b"\x89PNG"}
    assert {name.split(".")[1] for name in scans} == set(magic)
    for name in scans:
        with (tmp_path / name).open("rb") as f:
            assert f.read(8).startswith(magic[name.split(".")[1]])


def test_repeated_receipt_value_needs_its_own_cell(tmp_path):
    import json

    from tools.check_document_batch import samples

    truth = samples(tmp_path, 25400, repeat_items=True)
    fields = truth["receipt-3.pdf"]
    assert fields["line_items[3].amount"] == fields["line_items[0].amount"]
    tables = json.loads((tmp_path / "receipt-3.rows.json").read_text())
    atoms, extracted = [], []
    for row in range(4):
        for col, key in enumerate(("name", "quantity", "amount", "unit_price")):
            name = f"line_items[{row}].{key}"
            atoms.append(dict(atom_id=name, kind="cell", page_index=0, attributes=dict(row=row + 1, col=col)))
            extracted.append(dict(name=name, evidence=[dict(atom_id=name, page_index=0)]))
    bundle = dict(document=dict(pages=[dict(atoms=atoms)]), fields=extracted)
    assert not misplaced_items(bundle, tables)
    extracted[-2]["evidence"] = extracted[2]["evidence"]
    assert misplaced_items(bundle, tables) == ["line_items[3].amount"]


def test_same_quote_from_wrong_row_is_exact_but_not_grounded():
    from tests.unit.test_receipts import Builder, Table, extract, purchase
    from tools.check_invoice_batch import score

    lines = purchase()
    row = ["鼠标", "2", "25.00", "50.00"]
    lines[2] = Table([["品名", "数量", "单价", "行金额"], row, row.copy()])
    rev = Builder([lines]).build()
    fields = extract(lines)
    path = "line_items[1].amount"
    second = fields[path]
    bundle = dict(document=rev.model_dump(mode="json"), fields=[second])
    tables = [{"page_index": 0, "field_columns": {"amount": 3}, "item_rows": [{"row": 2, "item": 1}]}]
    assert score(bundle, {path: "50.00"}, tables=tables)["grounded"] == 1
    second["evidence"] = fields["line_items[0].amount"]["evidence"]
    result = score(bundle, {path: "50.00"}, tables=tables)
    assert result["exact"] == 1 and result["grounded"] == 0
    assert result["unmatched"] == result["misplaced"] == [path]


def test_low_dpi_scans_keep_rows_and_change_raster_size(tmp_path):
    from PIL import Image
    from tools.check_document_batch import mixed_scans, samples

    expected = samples(tmp_path, 26000, repeat_items=True)
    low = mixed_scans(tmp_path, 26000, repeat_items=True, low_dpi=True)
    assert {name.rsplit(".", 1)[0] + ".pdf": fields for name, fields in low.items()} == expected
    for name, dpi in (
        ("contract-0.jpg", 120),
        ("invoice-1.jpg", 130),
        ("contract-2.tiff", 140),
        ("receipt-3.jpg", 150),
    ):
        with Image.open(tmp_path / name) as image:
            assert tuple(image.info["dpi"]) == (dpi, dpi)
