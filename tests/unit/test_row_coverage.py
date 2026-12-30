"""A narrow row reading can cover taller local cell observations, never another vote."""

import pytest

from omniocr.fusion.align import Member, align_page
from omniocr.fusion.arbitrate import arbitrate


def line(name, text, left, right, top, bottom):
    engine = "E09" if name == "row" else "E10"
    return Member(
        name,
        engine,
        "tesseract" if name == "row" else "ppocrv5-mobile",
        text,
        [(left, top), (right, top), (right, bottom), (left, bottom)],
        0,
    )


def align(text, values=("1", "运费", "6", "597.40"), top=115):
    cells = [line(str(i), v, 10 + i * 100, 60 + i * 100, 100, 150) for i, v in enumerate(values)]
    row = line("row", text, 15, 354, top, top + 20)
    return align_page(0, {"E10": cells[::-1], "E09": [row]})


@pytest.mark.parametrize("text,expected", [("1运费6 597.40", 4), ("1运费 597.40", 3)])
def test_short_row_is_coverage_only(text, expected):
    regions = align(text)
    assert len(regions) == 4
    assert sum(any(m.merged and m.candidate_id == "row" for m in r.members) for r in regions) == expected
    for r in regions:
        outcome = arbitrate(r)
        assert outcome.chosen == [r.members[0].candidate_id]
        assert "qualified_consensus" not in outcome.reasons


def test_different_amount_ambiguous_omission_and_other_row_stay_visible():
    for regions in [
        align("1运费6 597.41"),
        align("1运费6 597.40", top=145),
        align("1 6 597.40", ("1", "6", "6", "597.40")),
        align("1运费6 597.40 99"),
    ]:
        assert any(m.candidate_id == "row" and not m.merged for r in regions for m in r.members)


def test_unresolved_row_separates_two_sortable_runs():
    from omniocr.domain.ir import Atom
    from omniocr.grounding.tables import _order_table_lines

    def atom(name, parent, kind, index, **attrs):
        return Atom(
            atom_id=name,
            parent_id=parent,
            page_index=0,
            kind=kind,
            reading_order=index,
            granularity="block" if kind == "table" else kind,
            attributes=attrs,
        )

    structure = [atom("table", "block", "table", 0, straddling_lines=1)]
    for i in range(4):
        structure.append(atom(f"cell{i}", "table", "cell", i, row=i // 2, col=i % 2))
    lines = [
        atom(str(n), f"cell{n}" if n != 9 else "block", "line", i) for i, n in enumerate([3, 2, 9, 1, 0])
    ]
    _order_table_lines(lines, structure)
    assert [a.atom_id for a in lines] == ["2", "3", "9", "0", "1"]
    assert [a.reading_order for a in lines] == list(range(5))


def test_cell_center_on_boundary_is_supported_but_an_extra_digit_is_not():
    row = line("row", "1运费6 597.40", 35, 338, 112, 131)
    cells = [
        line(str(i), v, 10 + i * 100, 60 + i * 100, 100, 150)
        for i, v in enumerate(("1", "运费", "6", "597.40"))
    ]
    assert len(align_page(0, {"E10": cells, "E09": [row]})) == 4
    changed = line("changed", "1运费6 597.400", 35, 338, 112, 131)
    assert len(align_page(0, {"E10": cells, "E09": [line("row", changed.text, 35, 338, 112, 131)]})) == 5
