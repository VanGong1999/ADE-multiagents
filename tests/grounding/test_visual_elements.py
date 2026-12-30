"""FR-14.8: tables, checkboxes, formulas, captions, stamps/signatures carry their own evidence."""

from __future__ import annotations

import pytest

from omniocr.domain.ir import DocumentRevision, PageIR
from omniocr.domain.states import PageOutcome
from omniocr.grounding.visual_elements import (
    CellSpec,
    chart_point,
    checkbox_atom,
    region_atom,
    table_atoms,
)


def test_table_cells_each_have_polygon_and_position() -> None:
    cells = [
        CellSpec(0, 0, (10, 10, 60, 30), "Item"),
        CellSpec(0, 1, (60, 10, 120, 30), "Qty"),
        CellSpec(1, 0, (10, 30, 60, 50), "Pen"),
        CellSpec(1, 1, (60, 30, 120, 50), "", empty_verified=True),
        CellSpec(2, 0, (10, 50, 120, 70), "", col_span=2),
    ]
    atoms = table_atoms(0, "t0", (10, 10, 120, 70), cells)
    tbl, *cs = atoms
    assert tbl.kind == "table" and tbl.attributes == {"rows": 3, "cols": 2}
    assert all(c.kind == "cell" and c.granularity == "cell" and c.polygon and c.parent_id == "t0" for c in cs)
    by = {(c.attributes["row"], c.attributes["col"]): c for c in cs}
    assert by[(1, 1)].attributes["content"] == "empty"  # verified blank
    assert by[(2, 0)].attributes["content"] == "unread"  # unknown ≠ empty
    assert by[(2, 0)].attributes["col_span"] == 2
    # atoms form a valid IR subtree
    DocumentRevision(
        document_id="d",
        revision=1,
        source_sha256="s",
        text_stream_id="d:text",
        text="",
        pages=[
            PageIR(
                page_index=0,
                width_px=200,
                height_px=100,
                render_dpi=300,
                render_artifact_id="a",
                render_sha256="h",
                outcome=PageOutcome.OK,
                atoms=atoms,
            )
        ],
    )


def test_cell_outside_table_or_duplicate_rejected() -> None:
    with pytest.raises(ValueError, match="outside"):
        table_atoms(0, "t", (0, 0, 50, 50), [CellSpec(0, 0, (40, 40, 90, 90))])
    with pytest.raises(ValueError, match="duplicate"):
        table_atoms(0, "t", (0, 0, 50, 50), [CellSpec(0, 0, (0, 0, 10, 10)), CellSpec(0, 0, (10, 0, 20, 10))])


@pytest.mark.parametrize(
    "fill,state", [(0.3, "checked"), (0.01, "unchecked"), (0.08, "unknown"), (None, "unknown")]
)
def test_checkbox_state_and_label_binding(fill, state) -> None:  # type: ignore[no-untyped-def]
    a = checkbox_atom(0, "cb1", (10, 10, 22, 22), fill, "p0-l3")
    assert a.attributes["state"] == state and a.attributes["label_atom_id"] == "p0-l3" and a.polygon
    assert (a.disposition.value == "needs_review") == (state == "unknown")


def test_formula_caption_stamp_signature_have_own_evidence() -> None:
    kinds = ["formula", "caption", "stamp", "signature", "figure"]
    atoms = [
        region_atom(0, f"r{i}", k, (i * 10, 0, i * 10 + 8, 8), color="red" if k == "stamp" else None)
        for i, k in enumerate(kinds)
    ]
    assert [a.kind for a in atoms] == kinds
    assert all(a.polygon and a.localization == "native" for a in atoms)


def test_chart_values_never_inferred_without_label() -> None:
    lbl = region_atom(0, "dl1", "caption", (0, 0, 10, 10), text="1,250")
    assert chart_point("Revenue", "2023", lbl).value == 1250.0
    p = chart_point("Revenue", "2024", None)
    assert p.value is None and p.reason == "no_visible_data_label" and p.evidence_atom_id is None
    bad = chart_point("Revenue", "2025", region_atom(0, "dl2", "caption", (0, 0, 10, 10), text="n/a"))
    assert bad.value is None and bad.reason == "label_not_numeric"


@pytest.mark.parametrize("text", ["NaN", "-inf", "1,25", "2%%", "9" * 350])
def test_chart_invalid_label_preserves_text_without_a_value(text: str) -> None:
    label = region_atom(0, "dl", "caption", (0, 0, 10, 10), text=text)
    point = chart_point("Orders", "Q1", label)
    assert point.value is None and point.reason == "label_not_numeric"
    assert point.raw_label == text and point.evidence_atom_id == label.atom_id


def test_chart_percent_keeps_scale_and_unit() -> None:
    label = region_atom(0, "dl", "caption", (0, 0, 10, 10), text="−12.5%")
    point = chart_point("Orders", "Q1", label)
    assert point.value == -12.5 and point.unit == "%" and point.raw_label == label.text
