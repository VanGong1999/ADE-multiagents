"""FR-11 export formats: XLSX never stores formulas, HTML escapes content, tables keep row/column shape."""

from __future__ import annotations

import io
import zipfile

import openpyxl

from omniocr.exports.formats import render_html, render_txt, render_xlsx

EVIL = ['=HYPERLINK("http://x","y")', "+1+1", "-2+3", "@SUM(A1)", "<script>alert(1)</script>", "a\x01b"]


def _bundle() -> dict:
    atoms = [
        {
            "atom_id": "l1",
            "parent_id": None,
            "kind": "line",
            "reading_order": 0,
            "text": EVIL[4],
            "attributes": {},
        },
        {
            "atom_id": "t1",
            "parent_id": None,
            "kind": "table",
            "reading_order": 1,
            "text": "",
            "attributes": {},
        },
    ]
    for i, v in enumerate(EVIL[:4]):
        atoms.append(
            {
                "atom_id": f"c{i}",
                "parent_id": "t1",
                "kind": "cell",
                "reading_order": 2 + i,
                "text": v,
                "attributes": {"row": i // 2, "col": i % 2},
            }
        )
    return {
        "document": {
            "document_id": "doc_x",
            "revision": 1,
            "pages": [{"page_index": 0, "outcome": "ok", "atoms": atoms}],
        },
        "fields": [
            {
                "name": "amount",
                "raw": EVIL[0],
                "normalized": EVIL[5],
                "disposition": "needs_review",
                "reasons": ["CRITICAL_FIELD_REQUIRES_REVIEW"],
                "evidence": [{"page_index": 0, "atom_id": "l1"}],
            }
        ],
    }


def test_xlsx_has_no_formulas_and_keeps_values() -> None:
    data = render_xlsx(_bundle())
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        xml = "".join(zf.read(n).decode() for n in zf.namelist() if n.endswith(".xml"))
    assert "<f>" not in xml and "<f " not in xml
    wb = openpyxl.load_workbook(io.BytesIO(data))
    assert wb.sheetnames == ["fields", "p1_t1"]
    fields = wb["fields"]
    assert fields["B2"].value == EVIL[0] and fields["B2"].data_type == "s" and fields["B2"].quotePrefix
    assert fields["C2"].value == "a\ufffdb"
    assert fields["E2"].value == "1" and fields["D2"].value == "needs_review"
    table = wb["p1_t1"]
    assert [[c.value for c in row] for row in table.iter_rows()] == [EVIL[0:2], EVIL[2:4]]
    assert all(c.data_type == "s" for row in table.iter_rows() for c in row)


def test_html_escapes_everything() -> None:
    out = render_html(_bundle()).decode()
    assert "<script>" not in out and "&lt;script&gt;" in out
    assert "default-src 'none'" in out and "<td>=HYPERLINK(&quot;http://x&quot;,&quot;y&quot;)</td>" in out


def test_txt_keeps_page_numbers() -> None:
    out = render_txt(_bundle()).decode()
    assert out.startswith("=== page 1 (ok) ===\n") and EVIL[4] in out


def test_reviewed_spreadsheets_keep_source_and_effective_values() -> None:
    import csv

    from omniocr.exports.service import render_csv

    bundle = _bundle()
    field = bundle["fields"][0]
    field.update(
        evidence=[{"atom_id": "annex", "page_index": 3}],
        raw="987.65",
        normalized="987.65",
        disposition="accepted",
        review={
            "source_raw": "=original",
            "source_evidence": [{"atom_id": "body", "page_index": 0}],
            "source_normalized": None,
            "decision": "correct",
            "decision_id": "d1",
        },
    )
    row = next(csv.DictReader(io.StringIO(render_csv(bundle).decode())))
    from omniocr.exports.service import render_markdown

    assert "p4:annex" in render_markdown(bundle).decode()
    assert (row["source_page_number"], row["source_atom_id"]) == ("1", "body")
    assert (row["page_index"], row["atom_id"]) == ("3", "annex")
    assert row["normalized"] == "987.65" and row["source_raw"] == "'=original"
    assert row["source_normalized"] == "" and row["decision_id"] == "d1"
    sheet = openpyxl.load_workbook(io.BytesIO(render_xlsx(bundle)))["fields"]
    values = dict(zip([c.value for c in sheet[1]], sheet[2], strict=True))
    assert values["source_raw"].value == "=original" and values["source_raw"].data_type == "s"
    assert (values["source_page_number"].value, values["source_atom_id"].value) == ("1", "body")
    assert (values["page_number"].value, values["atom_id"].value) == ("4", "annex")
    assert values["normalized"].value == "987.65" and values["review_decision"].value == "correct"


def test_jsonl_tables_keep_their_reading_position_and_heading() -> None:
    import json

    from omniocr.exports.formats import render_jsonl

    title = "第一章 金额"
    body = title + "\n第二章 说明"
    atoms = [
        ("b", "block", None, 0, ""),
        ("h2", "line", "b", 4, "第二章 说明"),
        ("t", "table", "b", 2, ""),
        ("c", "cell", "t", 3, "16.20"),
        ("h1", "line", "b", 1, title),
    ]
    page = dict(
        page_index=0,
        width_px=None,
        height_px=None,
        render_dpi=None,
        render_artifact_id=None,
        render_sha256=None,
        outcome="ok",
        atoms=[
            dict(
                atom_id=aid,
                kind=kind,
                parent_id=parent,
                reading_order=order,
                text=text,
                granularity=kind if kind in {"cell", "line"} else "block",
                page_index=0,
                text_span=[0, len(title)] if aid == "h1" else None,
                attributes={"row": 0, "col": 0} if kind == "cell" else {},
            )
            for aid, kind, parent, order, text in atoms
        ],
    )
    doc = dict(
        document_id="contract",
        revision=1,
        source_sha256="a" * 64,
        text_stream_id="source",
        text=body,
        pages=[page],
    )
    chunks = [json.loads(line) for line in render_jsonl({"document": doc}).splitlines()]
    assert [c["chunk_id"] for c in chunks] == ["h1", "t", "h2"]
    assert chunks[1]["heading_ancestry"] == [title]
    assert chunks[1]["rows"] == [["16.20"]]
    assert json.loads(chunks[1]["text"]) == chunks[1]["rows"]
    assert chunks[1]["index_key"] == "contract/r1/t" and chunks[1]["requires_review"]
    assert chunks[1]["cells"][0]["region"]["bbox"] is None
    assert chunks[0]["source_span"] == [0, len(title)]
    assert chunks[1]["source_span"] is None and chunks[1]["text_stream_id"] == "source"
    cell = next(a for a in page["atoms"] if a["kind"] == "cell")
    table = next(a for a in page["atoms"] if a["kind"] == "table")
    table["disposition"] = "accepted"
    cell["disposition"] = "accepted"
    assert not json.loads(render_jsonl({"document": doc}).splitlines()[1])["requires_review"]
    cell["attributes"]["content"] = "conflict"
    assert json.loads(render_jsonl({"document": doc}).splitlines()[1])["requires_review"]
    cell["attributes"] = {}
    unresolved = json.loads(render_jsonl({"document": doc}).splitlines()[1])
    assert unresolved["requires_review"]
    assert unresolved["rows"] is None and unresolved["structure_warning"]
    assert unresolved["cells"][0]["row"] is None and unresolved["cells"][0]["text"] == "16.20"


def test_merged_cells_remain_at_source_coordinates_in_exports_and_projections() -> None:
    from omniocr.exports.projection import _table

    bundle = _bundle()
    cells = [a for a in bundle["document"]["pages"][0]["atoms"] if a["kind"] == "cell"]
    cells[0]["attributes"]["col_span"] = 2
    cells[1]["attributes"]["col"] = 3
    expected = '<td colspan="2">=HYPERLINK(&quot;http://x&quot;,&quot;y&quot;)</td><td></td><td>+1+1</td>'
    assert expected in render_html(bundle).decode()
    wb = openpyxl.load_workbook(io.BytesIO(render_xlsx(bundle)))
    sheet = wb["p1_t1"]
    assert str(sheet.merged_cells) == "A1:B1"
    assert sheet["C1"].value in ("", None) and sheet["D1"].value == "+1+1"
    table = {"atom_id": "t1"}
    warnings: list[str] = []
    assert expected in _table({"t1": cells}, table, "html", warnings)
    assert _table({"t1": cells}, table, "json", warnings)[0]["col_span"] == 2
    assert "|  |  | +1+1 |" in _table({"t1": cells}, table, "markdown", warnings)
    assert warnings == ["markdown_flattened_spans:t1"]


def test_ambiguous_and_legacy_alternatives_cannot_supply_a_corrected_location() -> None:
    from omniocr.review.handoff import apply_decisions
    from omniocr.storage.models import ReviewDecisionRow

    bundle = _bundle()
    field = bundle["fields"][0]
    field.update(evidence=[{"atom_id": "body", "page_index": 0}], p_correct=0.7)
    decision = ReviewDecisionRow(
        stage="approval", decision="correct", target=f"field:{field['name']}", value="123"
    )
    legacy = {"atom_id": "a", "value": "123"}
    for choices in [
        [legacy],
        [{**legacy, "citation": {"atom_id": "b"}}],
        [{**legacy, "atom_id": k, "citation": {"atom_id": k}} for k in ("a", "b")],
    ]:
        field["alternatives"] = choices
        corrected = apply_decisions(bundle, [decision])["fields"][0]
        assert corrected["evidence"] == []
        assert corrected["review"]["source_evidence"] == field["evidence"]
        assert corrected["p_correct"] is None and corrected["review"]["source_p_correct"] == 0.7


def test_workbook_retains_literal_values_historical_items_and_actual_localization():
    import pytest

    from omniocr.exports.workbook import BatchWorkbook

    book = BatchWorkbook("en")
    filename = EVIL[0]
    meta = dict(
        source_filename=filename,
        revision=2,
        job_id="j",
        document_id="d",
        revision_sha256="abc",
        export_id="e",
        sha256="def",
    )
    identity = "00001234567890123456789"
    field = {
        "name": "id",
        "type": "string",
        "disposition": "needs_review",
        "normalized": identity,
        "raw": EVIL[1],
        "evidence": [{"page_index": 0, "atom_id": "a"}],
    }
    item = dict(
        field,
        name="items[0].label",
        normalized=EVIL[2],
        raw=EVIL[3],
        item=0,
        review={
            "decision": "correct",
            "visual_region": {"page_index": 1, "polygon": [[0, 0], [1, 0], [1, 1], [0, 1]]},
        },
    )
    bundle = {"document": {"pages": [{}, {}]}, "fields": [field, item]}
    book.append(meta, bundle, [], False)
    wb = openpyxl.load_workbook(io.BytesIO(book.render()))
    for sheet in wb:
        for row in sheet:
            assert all(cell.data_type != "f" and cell.quotePrefix for cell in row)
    overview = list(wb["Overview"].values)
    assert len(overview[0]) == 9 and overview[1][1] == filename
    assert overview[1][3] == "Historical" and not overview[1][6] and overview[1][7] == identity
    fields = list(wb["Fields"].values)
    assert fields[1][16] == "#/jobs/j/field/2/0/id"
    assert fields[2][16] == "#/jobs/j/field/2/1/items%5B0%5D.label"
    assert fields[1][5] == EVIL[1] and fields[2][4:6] == tuple(EVIL[2:4])
    evidence = list(wb["Evidence"].values)
    assert not evidence[1][8] and evidence[-1][3:5] == ("Visual region", "2")
    assert evidence[-1][8] == "[[0,0],[1,0],[1,1],[0,1]]"
    with pytest.raises(ValueError, match="cell exceeds Excel text limit"):
        BatchWorkbook("en").append(meta | {"source_filename": "𠮷" * 16384}, bundle, [], True)


def test_table_without_template_opens_on_grid_and_lists_uncertain_cells():
    bundle = _bundle()
    bundle["fields"] = []
    cells = [a for a in bundle["document"]["pages"][0]["atoms"] if a["kind"] == "cell"]
    for cell, status in zip(cells, ["text", "empty", "unread", "conflict"], strict=True):
        cell["attributes"]["content"] = status
    cells[1]["text"] = cells[2]["text"] = ""
    wb = openpyxl.load_workbook(io.BytesIO(render_xlsx(bundle)))
    assert wb.active.title == "p1_t1"
    assert wb["p1_t1"]["A1"].value == EVIL[0]
    assert wb["p1_t1"]["B2"].data_type == "s"
    assert wb["p1_t1"].column_dimensions["A"].width >= 20
    assert "fields" in wb.sheetnames
    assert list(wb["cell_review"].values)[1:] == [
        ("p1_t1", "A2", "unread", "c2"),
        ("p1_t1", "B2", "conflict", "c3"),
    ]


def test_xlsx_aggregate_limit_precedes_allocation(monkeypatch):
    import pytest

    from omniocr.exports import formats

    bundle = _bundle()
    monkeypatch.setattr(formats, "MAX_XLSX_GRID_CELLS", 7)
    page = bundle["document"]["pages"][0]
    bundle["document"]["pages"].append({**page, "page_index": 1})
    with pytest.raises(ValueError, match="workbook grid"):
        render_xlsx(bundle)


def test_first_pass_sheet_uses_physical_numbers_and_keeps_empty_separate_from_failures():
    from omniocr.exports.workbook import BatchWorkbook

    book = BatchWorkbook("en")
    meta = dict(
        source_filename=EVIL[0],
        revision=3,
        job_id="job",
        document_id="doc",
        revision_sha256="abc",
        export_id="exp",
        sha256="def",
    )
    mixed = [
        (True, ["E04", "E09", "PDF_TEXT"], [], []),
        (False, ["E04"], ["E09"], []),
        (False, [], [], ["E04"]),
        (False, ["E04", "E09"], [], []),
        (False, [], [], []),
    ]
    readings = [
        dict(page_index=i, dual=dual, readings=read, failed=failed, empty=empty)
        for i, (dual, read, failed, empty) in enumerate(mixed)
    ]
    book.append(meta, {"fields": [], "document": {"pages": [{}] * 5}}, [], True, readings)
    sheet = openpyxl.load_workbook(io.BytesIO(book.render()))["First pass"]
    assert all(c.data_type != "f" and c.quotePrefix for row in sheet for c in row)
    rows = list(sheet.values)[1:]
    assert [r[1] for r in rows] == [EVIL[0]] * 5
    assert [r[4] for r in rows] == ["1", "2", "3", "4", "5"]
    assert [r[5] for r in rows] == [
        "Dual OCR",
        "Single OCR",
        "No usable readings",
        "Independence unconfirmed",
        "No usable readings",
    ]
    assert rows[0][6] == "E04, E09, PDF_TEXT"
    assert rows[1][7] == "E09" and not rows[1][8]
    assert rows[2][8] == "E04" and not rows[2][7]
    assert not any(rows[4][6:9])


def test_split_review_requires_active_adjacent_bound_lines():
    from copy import deepcopy

    from omniocr.exports.workbook import BatchWorkbook

    head = "本合同价格为人民币（大写）壹拾贰万叁仟元整（￥12"
    tail = "3,000.00）（含税）"
    lines = [
        dict(
            kind="line",
            atom_id=str(i),
            reading_order=i,
            page_index=0,
            parent_id="p",
            text=value,
            text_span=[start, start + len(value)],
            localization="native",
            polygon=[[0, y], [50, y], [50, y + 8], [0, y + 8]],
        )
        for i, (value, start, y) in enumerate([(head, 0, 0), (tail, len(head) + 1, 10)])
    ]
    page = dict(page_index=0, render_artifact_id="img", outcome="ok", atoms=lines)
    bundle = dict(document=dict(pages=[page], text=head + "\n" + tail), page_artifacts={"0": "img"})
    meta = dict(
        source_filename="x",
        revision=1,
        job_id="j",
        document_id="d",
        revision_sha256="a",
        export_id="e",
        sha256="b",
    )
    bundle["fields"] = [dict(name="amount", unit="CNY", type="number", disposition="missing")]

    def included(data, current=True):
        book = BatchWorkbook("en")
        book.append(meta, data, [("field:amount", "pending", [], None, "r")], current)
        return "Split amount review" in openpyxl.load_workbook(io.BytesIO(book.render())).sheetnames

    assert included(bundle)
    assert not included(bundle, False)
    assert not included({**bundle, "page_artifacts": {"0": "other"}})
    for change in [
        dict(reading_order=2),
        dict(localization="estimated"),
        dict(text_span=[0, 1]),
        dict(attributes={"superseded_by": "new"}),
        dict(parent_id="other"),
    ]:
        other = deepcopy(bundle)
        other["document"]["pages"][0]["atoms"][1].update(change)
        assert not included(other)


def test_batch_units_follow_merged_headers_only_on_complete_grids():
    from tests.relations.helpers import HEADER, body, rev, table

    from omniocr.exports.workbook import BatchWorkbook

    meta = dict(
        source_filename="same.pdf",
        revision=3,
        job_id="j1",
        document_id="d",
        revision_sha256="a",
        export_id="x",
        sha256="b",
    )
    cells = HEADER + body(2, 1)
    doc = rev([table(0, 0, 50, 100, [60, 260, 120, 120], cells)]).model_dump(mode="json")
    book = BatchWorkbook("en", include_table_cells=True)
    bundle = {"fields": [], "document": doc}
    book.append(meta, bundle, [], False)
    atoms = doc["pages"][0]["atoms"]
    next(a for a in atoms if a["kind"] == "table")["attributes"]["irregular"] = True
    next(a for a in atoms if a["atom_id"] == "p0-tbl0-r2c2")["text"] = "=1+2"
    book.append(meta | {"job_id": "j2", "revision": 4}, bundle, [], True)
    wb = openpyxl.load_workbook(io.BytesIO(book.render()))
    sheet = wb["Table cells"]
    rows = list(sheet.values)[1:]
    assert len(rows) == 2 * len(cells)
    [merged] = [r for r in rows if r[-1] == "j1" and r[6] == "C1"]
    assert merged[7:9] == ("1", "2")
    old, new = [r for r in rows if r[6] == "C3"]
    assert old[2:4] == ("3", "Historical") and old[11:13] == ("金额 / 不含税", "元")
    assert new[2:4] == ("4", "Current") and new[10] == "=1+2" and not any(new[11:13])
    assert all(cell.data_type != "f" and cell.quotePrefix for row in sheet for cell in row)


def test_page_issues_open_first_and_do_not_leak_failure_details():
    from omniocr.exports.workbook import BatchWorkbook

    bundle = _bundle()
    bundle["document"]["pages"].extend(
        [
            {"page_index": 1, "outcome": "failed", "failure_reason": "IMAGE_TOO_LARGE:private", "atoms": []},
            {"page_index": 2, "outcome": "partial", "failure_reason": None, "atoms": []},
            {"page_index": 3, "outcome": "skipped", "failure_reason": EVIL[0], "atoms": []},
        ]
    )
    book = openpyxl.load_workbook(io.BytesIO(render_xlsx(bundle)))
    assert book.active.title == "page_issues"
    assert list(book.active.values)[1:] == [
        ("2", "failed", "IMAGE_TOO_LARGE"),
        ("3", "partial", ""),
        ("4", "skipped", ""),
    ]
    assert "fields" in book and "p1_t1" in book
    meta = dict(
        source_filename=EVIL[0],
        revision=1,
        job_id="job",
        document_id="doc",
        revision_sha256="abc",
        export_id="exp",
        sha256="def",
    )
    for locale, title in [("zh-CN", "异常页面"), ("en", "Page issues")]:
        summary = BatchWorkbook(locale)
        summary.append(meta, bundle, [], False)
        output = openpyxl.load_workbook(io.BytesIO(summary.render()))
        assert output.sheetnames[1] == title
        assert output.active["H2"].value == "2, 3, 4"
        issues = list(output[title].values)[1:]
        assert [row[4] for row in issues] == ["2", "3", "4"]
        assert issues[0][6] == "IMAGE_TOO_LARGE"
        assert issues[0][1] == EVIL[0] and output[title]["B2"].data_type == "s"
        assert issues[0][-1] == "job"


def test_batch_missing_field_navigation_is_current_and_review_only():
    from omniocr.exports.workbook import BatchWorkbook

    def render(current=True, pending=True, decision=None):
        book = BatchWorkbook("en")
        meta = dict(
            source_filename="contract.pdf",
            revision=2,
            job_id="j",
            document_id="d",
            revision_sha256="a",
            export_id="e",
            sha256="b",
        )
        texts = ["本项目费用限额为人民币（大写）壹仟", "贰佰元整（￥1,200.00元）（含税）"]
        lines = [
            dict(
                kind="line",
                atom_id=str(i),
                reading_order=i,
                page_index=0,
                localization="native",
                polygon=[[0, 0], [5, 0], [5, 5], [0, 5]],
                text=t,
            )
            for i, t in enumerate(texts)
        ]
        page = dict(page_index=0, render_artifact_id="img", outcome="ok", atoms=lines)
        fields = [
            dict(name="amount", unit="CNY", type="number", disposition="unsupported", review=decision),
            dict(name="signer", type="string", disposition="missing", review=decision),
        ]
        data = dict(
            document=dict(pages=[page], text="\n".join(texts)), page_artifacts={"0": "img"}, fields=fields
        )
        queue = [("field:" + f["name"], "pending", [], None, "r" + str(i)) for i, f in enumerate(fields)]
        book.append(meta, data, queue if pending else [], current)
        return openpyxl.load_workbook(io.BytesIO(book.render()))

    book = render()
    sheet = book["Field lookup"]
    _, limit, signer = sheet.values
    assert limit[2:6] == ("2", "amount", "1", "人民币")
    assert "budget" in limit[6] and limit[-2:] == ("r0", "j")
    assert not signer[4] and not signer[5] and "signature" in signer[6]
    assert all("1,200" not in str(c.value) for row in sheet for c in row)
    assert all(not r[4] for r in list(book["Fields"].values)[1:])
    for other in [render(False), render(pending=False), render(decision={"decision": "reject"})]:
        assert "Field lookup" not in other.sheetnames


def test_pending_ocr_sheet_keeps_group_boundaries_and_does_not_infer_line_evidence():
    from omniocr.exports.workbook import BatchWorkbook

    meta = dict(
        source_filename="contract.pdf",
        revision=2,
        job_id="j",
        document_id="d",
        revision_sha256="a",
        export_id="e",
        sha256="b",
    )

    def line(key, ids):
        return dict(atom_id=key, kind="line", text="00042", candidate_ids=ids, page_index=0, reading_order=0)

    def candidate(key, text, page=0, granularity="line"):
        return dict(candidate_id=key, engine_id="E04", text=text, page_index=page, granularity=granularity)

    lines = [line("first", ["a", "wrong", "word"]), line("second", ["b"]), line("uncited", ["b"])]
    page = dict(page_index=0, outcome="ok", atoms=lines)
    doc = dict(
        pages=[page],
        text="00042",
        candidates=[
            candidate("a", EVIL[0]),
            candidate("b", "0042"),
            candidate("wrong", "another page", 1),
            candidate("word", "word candidate", granularity="word"),
        ],
    )
    reasons = ["OCR_SOURCE_CONFLICT"]
    groups = [
        dict(target="page:0", atom_id=key, source_atoms=[key], reasons=reasons) for key in ("first", "second")
    ]
    data = dict(document=doc, fields=[], verification={"reviews": groups})

    def render(pending, current=True):
        book = BatchWorkbook("en", include_ocr_conflicts=True)
        book.append(meta, data, pending, current)
        return openpyxl.load_workbook(io.BytesIO(book.render()))

    pending = [("page:0", "pending", reasons, key, "review-" + key) for key in ("first", "second")]
    sheet = render(pending)["OCR conflicts"]
    _, first, second = sheet.values
    assert first[6:12] == ("first", "00042", "E04", EVIL[0], "Line", "a") and sheet["J2"].data_type == "s"
    assert second[9:15] == ("0042", "Multiple regions", "b", "", "review-second", "j")
    assert first[13] == "review-first"
    assert first[16] == "#/jobs/j/source/2/0/first"
    assert second[16] == "#/jobs/j/source/2/0/second"
    assert sheet["Q2"].data_type == "s" and sheet["Q2"].hyperlink is None
    assert "OCR conflicts" not in render([]).sheetnames
    assert "OCR conflicts" not in render(pending, False).sheetnames
    only = render([("page:0", "pending", [*reasons, "OCR_PAGE_COMPARISON"], "first", "page")])
    _, row = only["OCR conflicts"].values
    assert row[5] == "Page and reading order" and not any(row[6:13]) and row[13] == "page"
    assert row[16] == "#/jobs/j/page/2/0"


def test_excel_source_code_is_local_and_encoded():
    from omniocr.exports.workbook import _source_code

    assert _source_code("job_a", 3, 1, "p1:row/1#2") == "#/jobs/job_a/source/3/1/p1%3Arow%2F1%232"
    assert not _source_code("../other", 3, 1, "a")
    assert not _source_code("job_a", 0, 1, "a")
    assert not _source_code("job_a", 1, 1, "bad\nline")
    assert not _source_code("job_a", 1, 1, "x" * 257)


def test_workbook_evidence_locations_follow_the_visible_transcript():
    from omniocr.exports.workbook import BatchWorkbook

    meta = dict(
        source_filename="a.pdf",
        revision=5,
        job_id="job_a",
        document_id="d",
        revision_sha256="abc",
        export_id="e",
        sha256="def",
    )
    atoms = [
        dict(atom_id="line/1", page_index=0, kind="line"),
        dict(atom_id="old", page_index=0, kind="line", attributes={"superseded_by": "line/1"}),
        dict(atom_id="stamp", page_index=0, kind="stamp"),
    ]
    pages = [dict(page_index=0, atoms=atoms), dict(page_index=1, outcome="failed", atoms=[])]
    refs = [dict(page_index=0, atom_id=a["atom_id"]) for a in atoms] + [dict(page_index=1)]
    field = dict(
        name="amount",
        disposition="needs_review",
        evidence=refs,
        review={"visual_region": dict(page_index=0, polygon=[[0, 0], [1, 0], [1, 1]])},
    )
    book = BatchWorkbook("zh-CN")
    book.append(meta, {"document": {"pages": pages}, "fields": [field]}, [], True)
    wb = openpyxl.load_workbook(io.BytesIO(book.render()))
    header, *rows = wb["证据定位"].values
    assert "原文定位码" in header[11]
    assert [r[11] for r in rows] == [
        "#/jobs/job_a/source/5/0/line%2F1",
        "#/jobs/job_a/page/5/0",
        "#/jobs/job_a/page/5/0",
        "",
        "#/jobs/job_a/page/5/0",
    ]
