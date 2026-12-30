"""P4-F5: a row-level OCR line that reads across cell rules is split into per-cell segments only along
measured word boxes; any unmeasured or boundary-crossing word leaves the line whole and the cells in
conflict."""

from __future__ import annotations

from omniocr.domain.ir import Atom, Candidate, DocumentRevision, PageIR, PageOutcome
from omniocr.domain.table_grid import GridCell, TableGrid
from omniocr.grounding.tables import attach_tables

TEXT = "Item Qty Price"
WORDS = [("Item", 0, (20, 20, 70, 40)), ("Qty", 5, (120, 20, 160, 40)), ("Price", 9, (220, 20, 280, 40))]
GRID = TableGrid(
    (10, 10, 310, 50),
    [10, 50],
    [10, 110, 210, 310],
    [GridCell(0, c, 1, 1, (10 + 100 * c, 10, 110 + 100 * c, 50)) for c in range(3)],
)


def _rect(b: tuple[float, float, float, float]) -> list[tuple[float, float]]:
    return [(b[0], b[1]), (b[2], b[1]), (b[2], b[3]), (b[0], b[3])]


def _rev(
    words: list[tuple[str, int, tuple[float, float, float, float]]], loc: str = "native"
) -> DocumentRevision:
    cand = Candidate(
        candidate_id="c1",
        engine_id="E09",
        engine_version="tesseract 4.1.1",
        attempt_id="a1",
        page_index=0,
        granularity="line",
        text=TEXT,
        polygon=_rect((20, 20, 280, 40)),
        localization="native",
        native_scores=[],
    )
    atoms = [
        Atom(
            atom_id="b0",
            parent_id=None,
            page_index=0,
            kind="block",
            reading_order=0,
            text=TEXT,
            text_span=(0, len(TEXT)),
            polygon=_rect((10, 10, 310, 50)),
            localization="native",
            granularity="block",
        ),
        Atom(
            atom_id="l0",
            parent_id="b0",
            page_index=0,
            kind="line",
            reading_order=0,
            text=TEXT,
            text_span=(0, len(TEXT)),
            polygon=_rect((20, 20, 280, 40)),
            localization="native",
            granularity="line",
            candidate_ids=["c1"],
        ),
    ]
    for i, (w, start, box) in enumerate(words):
        atoms.append(
            Atom(
                atom_id=f"l0-w{i}",
                parent_id="l0",
                page_index=0,
                kind="word",
                reading_order=i,
                text=w,
                text_span=(start, start + len(w)),
                polygon=_rect(box),
                localization=loc,  # type: ignore[arg-type]
                granularity="word",
                error_bound_px=2.0 if loc == "estimated" else None,
            )
        )
    page = PageIR(
        page_index=0,
        width_px=320,
        height_px=60,
        render_dpi=150,
        render_artifact_id=None,
        render_sha256=None,
        outcome=PageOutcome.OK,
        atoms=atoms,
    )
    return DocumentRevision(
        document_id="d",
        revision=1,
        source_sha256="0" * 64,
        text_stream_id="t",
        text=TEXT,
        pages=[page],
        candidates=[cand],
    )


def _cells(rev: DocumentRevision) -> dict[int, list[str]]:
    atoms = rev.pages[0].atoms
    cell_col = {a.atom_id: int(a.attributes["col"] or 0) for a in atoms if a.kind == "cell"}
    out: dict[int, list[str]] = {}
    for a in atoms:
        if a.kind == "line" and a.parent_id in cell_col:
            out.setdefault(cell_col[a.parent_id], []).append(a.text)
    return out


def test_line_across_cells_is_split_along_word_boxes() -> None:
    rev, [rep] = attach_tables(_rev(WORDS), {0: [GRID]})
    assert rep.split_lines == 1 and rep.straddling_lines == 0 and rep.lines_in_cells == 3
    assert _cells(rev) == {0: ["Item"], 1: ["Qty"], 2: ["Price"]}
    idx = rev.atom_index()
    assert "l0" not in idx
    assert [idx[f"l0-s{i}"].reading_order for i in range(3)] == [0, 1, 2]
    for i in range(3):
        seg = idx[f"l0-s{i}"]
        assert seg.candidate_ids == ["c1"] and seg.attributes["split_from"] == "l0"
        assert rev.text[seg.text_span[0] : seg.text_span[1]] == seg.text  # type: ignore[index]
        assert idx[f"l0-w{i}"].parent_id == seg.atom_id
    cells = [a for a in rev.pages[0].atoms if a.kind == "cell"]
    assert all(c.attributes["content"] != "conflict" for c in cells)


def test_word_crossing_a_rule_keeps_the_line_whole_and_cells_in_conflict() -> None:
    crossing = [*WORDS[:2], ("Price", 9, (190, 20, 280, 40))]
    rev, [rep] = attach_tables(_rev(crossing), {0: [GRID]})
    assert rep.split_lines == 0 and rep.straddling_lines == 1
    assert "l0" in rev.atom_index() and _cells(rev) == {}
    cells = [a for a in rev.pages[0].atoms if a.kind == "cell"]
    assert {c.attributes["content"] for c in cells} == {"conflict"}


def test_estimated_word_boxes_are_not_split_evidence() -> None:
    rev, [rep] = attach_tables(_rev(WORDS, loc="estimated"), {0: [GRID]})
    assert rep.split_lines == 0 and rep.straddling_lines == 1


def test_words_that_miss_visible_text_do_not_split() -> None:
    rev, [rep] = attach_tables(_rev(WORDS[:2]), {0: [GRID]})
    assert rep.split_lines == 0 and rep.straddling_lines == 1


def test_grid_order_preserves_spans_and_surrounding_text() -> None:
    from dataclasses import replace

    base = _rev(WORDS)
    page = base.pages[0]
    block, line = page.atoms[:2]
    lines = [
        line.model_copy(
            update={
                "atom_id": text,
                "text": text,
                "text_span": (start, start + len(text)),
                "polygon": _rect(box),
                "reading_order": i,
            }
        )
        for i, (text, start, box) in enumerate(reversed(WORDS))
    ]
    footer = line.model_copy(
        update={"atom_id": "footer", "polygon": _rect((12, 59, 115, 78)), "reading_order": 3}
    )
    rev = base.model_copy(update={"pages": [page.model_copy(update={"atoms": [block, *lines, footer]})]})
    for irregular in [False, True]:
        ordered, _ = attach_tables(rev, {0: [replace(GRID, irregular=irregular)]})
        output = [a for a in ordered.pages[0].atoms if a.kind == "line"]
        assert [a.atom_id for a in output] == (
            ["Price", "Qty", "Item", "footer"] if irregular else ["Item", "Qty", "Price", "footer"]
        )
        assert [a.reading_order for a in output] == [0, 1, 2, 3]
        assert output[-1] is footer
        for a in output:
            assert a.text_span and ordered.text[slice(*a.text_span)] == a.text


def test_unassigned_lines_are_separate_from_cell_values() -> None:
    import io
    import json

    import openpyxl

    from omniocr.exports.formats import render_jsonl, render_xlsx
    from omniocr.grounding.crossing_lines import crossing_lines

    rev, _ = attach_tables(_rev(WORDS, loc="estimated"), {0: [GRID]})
    bundle = {"document": rev.model_dump(mode="json"), "fields": []}
    page = bundle["document"]["pages"][0]
    links = crossing_lines(page)
    [tid] = links
    [entry] = links[tid]["lines"]
    assert entry["line_id"] == "l0" and len(entry["cells"]) == 3
    chunks = [json.loads(row) for row in render_jsonl(bundle).splitlines()]
    [chunk] = [row for row in chunks if row.get("unassigned_lines")]
    assert chunk["unassigned_lines"] == links[tid] and chunk["requires_review"]
    assert chunk["rows"] == [["", "", ""]]
    line = next(a for a in page["atoms"] if a["atom_id"] == "l0")
    line["text"] = "=1+1"
    book = openpyxl.load_workbook(io.BytesIO(render_xlsx(bundle)))
    assert list(book["unassigned_lines"].values)[1:] == [
        ("p1_t1", "1", "A1, B1, C1", "=1+1", "l0", "check_source")
    ]
    assert book["unassigned_lines"]["D2"].data_type == "s"
    assert all(not c.value for c in book["p1_t1"][1])
    line["attributes"]["superseded_by"] = "new"
    assert crossing_lines(page)[tid] == {"reported": 1, "lines": [], "incomplete": True}
    book = openpyxl.load_workbook(io.BytesIO(render_xlsx(bundle)))
    assert book["unassigned_lines"]["F2"].value == "incomplete_check_page"
    assert not book["unassigned_lines"]["D2"].value


def test_measured_word_split_does_not_duplicate_source() -> None:
    from omniocr.grounding.crossing_lines import crossing_lines

    rev, _ = attach_tables(_rev(WORDS), {0: [GRID]})
    assert not crossing_lines(rev.pages[0].model_dump(mode="json"))


def test_batch_crossings_keep_original_text_independent_of_optional_grid() -> None:
    import io

    import openpyxl

    from omniocr.exports.workbook import BatchWorkbook

    rev, _ = attach_tables(_rev(WORDS, loc="estimated"), {0: [GRID]})
    bundle = {"document": rev.model_dump(mode="json"), "fields": []}
    line = next(a for a in bundle["document"]["pages"][0]["atoms"] if a["atom_id"] == "l0")
    line["text"] = "=1+1"
    meta = dict(
        source_filename="same.pdf",
        revision=2,
        job_id="j1",
        document_id="d",
        revision_sha256="a",
        export_id="x",
        sha256="b",
    )
    for enabled in (False, True):
        book = BatchWorkbook("en", include_table_cells=enabled)
        book.append(meta, bundle, [], False)
        wb = openpyxl.load_workbook(io.BytesIO(book.render()))
        assert ("Table cells" in wb.sheetnames) == enabled
        assert list(wb["Unassigned lines"].values)[1:] == [
            (
                "1",
                "same.pdf",
                "2",
                "Historical",
                "1",
                "p1_t1",
                "A1, B1, C1",
                "=1+1",
                "l0",
                "check_source",
                "j1",
            )
        ]
        assert wb["Unassigned lines"]["H2"].data_type == "s"
        if enabled:
            assert all(
                row[9] == "conflict" and not any(row[10:13]) for row in list(wb["Table cells"].values)[1:]
            )


def test_fractional_row_padding_requires_an_unambiguous_native_ink_box() -> None:
    from dataclasses import replace

    grid = TableGrid(
        (10, 0, 110, 120),
        [0, 60, 120],
        [10, 110],
        [GridCell(i, 0, 1, 1, (10, i * 60, 110, (i + 1) * 60)) for i in range(2)],
    )
    base = _rev([])
    block, line = base.pages[0].atoms
    mark = (28, 20, 66, 40)
    for y1, ink, irregular, ok in [
        (64.25, [mark], False, True),
        (64.5, [mark], False, True),
        (64.51, [mark], False, False),
        (64.25, [], False, False),
        (64.25, [mark], True, False),
        (64.25, [mark, (26, 42, 58, 55)], False, False),
        (64.25, [(26, 37, 68, 61)], False, False),
        (64.25, [(28, 20, 30, 40)], False, False),
    ]:
        polygon = _rect((20, 8, 70, y1))
        sample = line.model_copy(update={"polygon": polygon})
        page = base.pages[0].model_copy(update={"atoms": [block, sample], "height_px": 130})
        doc, [report] = attach_tables(
            base.model_copy(update={"pages": [page]}), {0: [replace(grid, irregular=irregular)]}, {0: ink}
        )
        observed = doc.atom_index()["l0"]
        assert observed.polygon == polygon
        assert observed.text_span == line.text_span
        assert (observed.parent_id == "p0-tbl0-r0c0") == ok
        assert report.straddling_lines == int(not ok)


def test_matching_cross_column_segment_shows_once_and_retains_both_sources():
    from dataclasses import replace

    for case in ("exact", "irregular", "different", "same_engine", "offset", "estimated", "unlinked"):
        rev = _rev(WORDS)
        page = rev.pages[0]
        value = "Prices" if case == "different" else "Price"
        text = TEXT + "\n" + value
        box = _rect((215, 39, 285, 48) if case == "offset" else (215, 15, 285, 45))
        extra = rev.candidates[0].model_copy(
            update={
                "candidate_id": "c2",
                "engine_id": "E09" if case == "same_engine" else "E04",
                "text": value,
                "polygon": box,
            }
        )
        line = page.atoms[1].model_copy(
            update={
                "atom_id": "line2",
                "reading_order": 2,
                "text": value,
                "text_span": (len(TEXT) + 1, len(text)),
                "candidate_ids": [] if case == "unlinked" else ["c2"],
                "polygon": box,
                "localization": "estimated" if case == "estimated" else "native",
            }
        )
        rev = rev.model_copy(
            update={
                "pages": [page.model_copy(update={"atoms": [*page.atoms, line]})],
                "text": text,
                "candidates": [*rev.candidates, extra],
            }
        )
        after, _ = attach_tables(rev, {0: [replace(GRID, irregular=case == "irregular")]})
        cell = next(a for a in after.pages[0].atoms if a.kind == "cell" and a.attributes["col"] == 2)
        assert after.text == text and after.candidates == rev.candidates
        assert _cells(after)[2] == ["Price", value]
        assert cell.text == ("Price" if case == "exact" else "Price " + value)
        assert bool(cell.attributes.get("overlapping_readings")) == (case == "exact")


def test_compact_integer_requires_a_unique_measured_mark() -> None:
    from omniocr.grounding.tables import _compact_integer

    base = _rev(WORDS)
    primary = base.candidates[0].model_copy(update={"engine_id": "E04", "candidate_id": "p", "text": "7d)"})
    row = base.candidates[0].model_copy(update={"text": "Item 7 Price"})
    line = (
        base.pages[0]
        .atoms[1]
        .model_copy(
            update={
                "text": "7d)",
                "candidate_ids": ["p"],
                "polygon": _rect((120, 11, 140, 47)),
            }
        )
    )
    word = line.model_copy(
        update={
            "text": "7",
            "candidate_ids": ["c1"],
            "polygon": _rect((125, 18, 135, 34)),
            "attributes": {"split_from": "row", "split_by": "word_boxes"},
        }
    )
    mark = (121, 18, 139, 34)
    cell = (110, 10, 210, 50)
    for text, expected in [
        ("7d)", "7"),
        ("7", "7"),
        ("77", None),
        ("7.0", None),
        ("7kg", None),
        ("8d)", None),
        ("-7", None),
    ]:
        cand = primary.model_copy(update={"text": text})
        whole = line.model_copy(update={"text": text})
        candidates = {"p": cand, "c1": row}
        assert _compact_integer([word, whole], candidates, cell, [mark]) == expected
        grid = (10, 10, 310, 150)
        assert _compact_integer([word, whole], candidates, cell, [mark, grid], grid) == expected
        assert _compact_integer([word, whole], candidates, cell, [mark, cell], grid) is None
        for ink in (None, [], [mark, (165, 20, 180, 29)], [(120, 18, 180, 34)], [(120, 18, 129, 34)]):
            assert _compact_integer([word, whole], candidates, cell, ink) is None
        assert _compact_integer([word, whole], {}, cell, [mark]) is None
