"""Layout context must carry every header level and every cell of a source row together."""

import pytest
from tests.relations.helpers import HEADER, body, line, rev, table
from tests.unit.test_extraction import ENV, INVOICE, page_artifacts

from omniocr.extraction.context import chunk, units_of
from omniocr.extraction.engine import ExtractionEngine
from omniocr.extraction.providers import RulesProvider


@pytest.mark.parametrize("column_first", [False, True])
@pytest.mark.parametrize("limit", [2200, 2500, 8000])
def test_header_band_and_source_rows_survive_boundary(limit, column_first):
    headings = [dict(c, text="项目名称") if c["text"] == "名称" else c for c in HEADER]
    grid = table(0, 0, 50, 160, [60, 240, 120, 120], headings + body(2, 50))
    if column_first:
        grid = [
            c.model_copy(update={"reading_order": int(c.attributes["col"]) * 100 + int(c.attributes["row"])})
            if c.kind == "cell"
            else c
            for c in grid
        ]
    notes = [line(0, i, "A" * n, 10, 30 * i) for i, n in enumerate([1950] * 3 + [1969])]
    doc = rev([[*notes, *grid]])
    original = doc.model_dump()
    units = units_of(doc)
    parts = chunk(units, max_chars=limit)
    headers = {u.atom_id for u in units if u.header}
    assert len(headers) == 5
    assert [u for part in parts for u in part.units] == units
    for part in parts:
        assert len(part.render()) <= limit
        cells = [u for u in part.units if u.kind == "cell"]
        if not cells:
            continue
        assert headers <= part.atom_ids
        assert not {u.atom_id for u in cells}.intersection(u.atom_id for u in part.repeated)
        rows = {c.row for c in cells if not c.header}
        for r in rows:
            assert {c.col for c in cells if c.row == r} == {0, 1, 2, 3}
    result = ExtractionEngine(INVOICE, [RulesProvider()], max_chars=limit).run(doc, page_artifacts(doc), ENV)
    assert result.arrays["line_items"]["items"] == 50
    assert result.arrays["line_items"]["incomplete_keys"] == 0
    fields = {f["name"]: f for f in result.fields}
    for i in range(50):
        for key, col, value in (("name", 1, f"货物{i + 1}"), ("amount", 2, f"{100 + i}.00")):
            f = fields[f"line_items[{i}].{key}"]
            assert f["normalized"] == value
            assert f["evidence"][0]["atom_id"] == f"p0-tbl0-r{i + 2}c{col}-l0"
    assert doc.model_dump() == original


def test_long_last_cell_cannot_overflow_a_chunk_with_unrelated_text():
    from omniocr.extraction.context import Unit

    units = [
        Unit("note", 0, "line", "x" * 1700),
        Unit("header", 0, "cell", "项目名称", "t", 0, 0, header=True),
        Unit("a", 0, "cell", "a", "t", 1, 0),
        Unit("b", 0, "cell", "b" * 1150, "t", 1, 1),
    ]
    parts = chunk(units, 2200)
    assert all(len(p.render()) <= 2200 for p in parts)
    assert any({"header", "a", "b"} <= p.atom_ids and "note" not in p.atom_ids for p in parts)


@pytest.mark.parametrize("flag", [{"irregular": True}, {"grid_agreement": False}])
def test_disputed_table_retains_reading_order(flag):
    grid = table(0, 0, 50, 160, [60, 240, 120, 120], HEADER + body(2, 2))
    grid[0] = grid[0].model_copy(update={"attributes": {**grid[0].attributes, **flag}})
    grid = [
        a.model_copy(update={"reading_order": 10000 - a.reading_order}) if a.kind == "cell" else a
        for a in grid
    ]
    ordered = units_of(rev([grid]))
    assert [u.atom_id for u in ordered] == [a.atom_id for a in reversed(grid) if a.kind == "cell"]


def test_oversized_row_isolated_with_its_own_headers_and_no_neighbouring_notes():
    from omniocr.extraction.context import Unit

    units = [
        Unit("before", 0, "line", "before"),
        Unit("header", 0, "cell", "项目名称", "t", 0, 0, header=True),
        Unit("a", 0, "cell", "a" * 1500, "t", 1, 0),
        Unit("b", 0, "cell", "b" * 1500, "t", 1, 1),
        Unit("after", 0, "line", "after"),
    ]
    parts = chunk(units, 2200)
    assert [part.atom_ids for part in parts] == [{"before", "header"}, {"header", "a", "b"}, {"after"}]
    assert parts[1].repeated == [units[1]]
