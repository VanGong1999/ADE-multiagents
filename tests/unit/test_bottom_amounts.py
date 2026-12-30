"""Retain edge-padded readings and their conflict status, never guess across rows."""

import pytest

from omniocr.domain.ir import Atom, PageIR
from omniocr.domain.table_grid import GridCell, TableGrid
from omniocr.grounding.tables import _page_tables

pytestmark = pytest.mark.unit


def line(name, value, x, bottom, *, top=69, loc="native", candidate=None):
    return Atom(
        atom_id=name,
        kind="line",
        parent_id="p0",
        page_index=0,
        granularity="line",
        text=value,
        reading_order=x,
        polygon=[(x, top), (x + 56, top), (x + 56, bottom), (x, bottom)],
        localization=loc,
        candidate_ids=[candidate or name],
    )


def ground(lines, *, irregular=False, multiple=False):
    page = PageIR(
        page_index=0,
        width_px=400,
        height_px=400,
        render_dpi=200,
        render_artifact_id="r",
        render_sha256="a" * 64,
        outcome="ok",
        atoms=lines,
    )
    grid = TableGrid(
        (0, 0, 200, 120),
        [0, 60, 120],
        [0, 100, 200],
        [
            GridCell(i, j, 1, 1, (j * 100, i * 60, (j + 1) * 100, (i + 1) * 60))
            for i in range(2)
            for j in range(2)
        ],
        irregular,
    )
    return _page_tables(page, [grid] * (2 if multiple else 1), None)


def test_bottom_pair_with_small_overrun_retains_original_values_and_conflict():
    rows = [line("a", "3,122.85", 1, 128), line("t", "405.97", 102, 126)]
    atoms, parents, reports, replaced = ground(rows)
    assert parents == {"a": "p0-tbl0-r1c0", "t": "p0-tbl0-r1c1"}
    assert not replaced and reports[0].straddling_lines == 2
    cells = [a for a in atoms if a.attributes.get("edge_evidence")]
    assert [a.text for a in cells] == ["3,122.85", "405.97"]
    assert all(a.attributes["content"] == "conflict" and a.disposition == "needs_review" for a in cells)


@pytest.mark.parametrize(
    "case",
    [
        "footer",
        "unpaired",
        "extra",
        "same",
        "malformed",
        "adjacent",
        "estimated",
        "multiple",
        "irregular",
        "offset",
        "interior",
    ],
)
def test_ambiguous_or_interior_readings_remain_separate(case):
    a = line("a", "3,122.85", 1, 128)
    b = line("b", "405.97", 102, 126)
    rows = [a, b]
    if case == "footer":
        rows[0] = line("a", "123.45", 1, 142)
    elif case == "unpaired":
        rows.pop()
    elif case == "extra":
        rows.append(line("d", "12.00", 1, 127))
    elif case == "same":
        rows[0] = line("a", "3,122.85", 1, 128, candidate="b")
    elif case == "malformed":
        rows[0] = line("a", "31,22.85", 1, 128)
    elif case == "adjacent":
        rows[0] = line("a", "123.45", 53, 128)
    elif case == "estimated":
        rows[0] = line("a", "3,122.85", 1, 128, loc="estimated")
    elif case == "offset":
        rows[0] = line("a", "123.45", 1, 127, top=60)
    elif case == "interior":
        rows = [line("a", "123.45", 1, 68, top=9), line("t", "15.00", 102, 66, top=9)]
    atoms, parents, _, _ = ground(rows, irregular=case == "irregular", multiple=case == "multiple")
    assert not parents and not any(a.attributes.get("edge_evidence") for a in atoms)
