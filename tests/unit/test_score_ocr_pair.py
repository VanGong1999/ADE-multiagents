from tools.score_ocr_pair import compare_fields


def test_same_error_and_missing_values_do_not_count_as_correct_agreement():
    truth = dict(a="1", b="2", c="3", d="4", e="5")

    def result(**values):
        return {
            "document": {"text": "1"},
            "fields": [
                {"name": k, "normalized": v, "raw": v, "disposition": "accepted"} for k, v in values.items()
            ],
        }

    counts = compare_fields(truth, result(a="1", b="9", c="4", d="4"), result(a="1", b="9", c="3"))
    assert counts["agree_wrong"] == counts["agree_correct"] == counts["disagree"] == 1
    assert counts["both_missing"] == counts["one_missing"] == 1
    assert counts["E04_wrong_accept"] == 2 and counts["E01_wrong_accept"] == 1
    assert counts["E04_matched_with_source"] == 0


def test_invoice_grid_rejects_swapped_taxes_wrong_spans_and_ambiguous_cells():
    from tools.score_ocr_pair import INVOICE_GRID, invoice_grid_score

    cells = [
        dict(
            atom_id=f"{r}-{c}",
            kind="cell",
            parent_id="t",
            text=v,
            attributes=dict(row=r, col=c, row_span=rs, col_span=cs, content="text"),
        )
        for (r, c, rs, cs), v in INVOICE_GRID.items()
    ]
    doc = dict(pages=[dict(page_index=0, outcome="ok", atoms=[dict(atom_id="t", kind="table"), *cells])])
    by_id = {c["atom_id"]: c for c in cells}
    by_id["0-3"]["text"] = "金额(元)"
    assert invoice_grid_score(doc) == dict(
        expected=16, observed=16, tables=1, placed=16, verbatim=15, normalized=16, complete_items=2
    )
    a, b = by_id["2-4"], by_id["3-4"]
    a["text"], b["text"] = b["text"], a["text"]
    by_id["0-3"]["attributes"]["col_span"] = 1
    by_id["2-1"]["attributes"]["content"] = "conflict"
    doc["pages"][0]["atoms"].append(dict(by_id["3-1"], atom_id="dup"))
    assert invoice_grid_score(doc) == dict(
        expected=16, observed=17, tables=1, placed=14, verbatim=11, normalized=11, complete_items=0
    )
