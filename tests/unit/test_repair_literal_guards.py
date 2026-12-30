"""Filling additional cells does not authorize a repair to erase earlier key/value evidence."""

import pytest

from omniocr.repair.accept import accept_table_cells


@pytest.mark.parametrize("replacement", ["名称:Bue River", "名称:BlueRiver!", "Blue River"])
def test_table_repair_rejects_changed_literal_key_value(replacement: str) -> None:
    cells = [(0.0, 0.0, 100.0, 20.0), (0.0, 20.0, 100.0, 40.0)]
    verdict = accept_table_cells(
        cells,
        1,
        cells,
        protected=[(cells[0], "名称:Blue River")],
        recognized=[(cells[0], replacement), (cells[1], "newly read")],
    )
    assert not verdict.accepted and verdict.reason == "existing_cell_text_changed"


def test_table_repair_accepts_more_cells_when_literal_key_value_survives_tokenization() -> None:
    cells = [(0.0, 0.0, 100.0, 20.0), (0.0, 20.0, 100.0, 40.0)]
    verdict = accept_table_cells(
        cells,
        1,
        cells,
        protected=[(cells[0], "名称:Blue River")],
        recognized=[
            ((0.0, 0.0, 20.0, 20.0), "名称:"),
            ((20.0, 0.0, 60.0, 20.0), "Blue"),
            ((60.0, 0.0, 100.0, 20.0), "River"),
            (cells[1], "newly read"),
        ],
    )
    assert verdict.accepted and verdict.reason == "cells_filled"


@pytest.mark.parametrize("changed", ["16.20", "−16.28", "−1620", "−16.20 extra"])
def test_numeric_table_cell_survives_repair_without_changing_its_literal(changed: str) -> None:
    from omniocr.domain.ir import DocumentRevision, PageIR
    from omniocr.grounding.visual_elements import CellSpec, table_atoms
    from omniocr.repair.diagnose import diagnose

    first, second = (0.0, 0.0, 100.0, 20.0), (0.0, 20.0, 100.0, 40.0)
    atoms = table_atoms(
        0, "table", (0, 0, 100, 40), [CellSpec(0, 0, first, "−16.20"), CellSpec(1, 0, second)]
    )
    page = PageIR(
        page_index=0,
        width_px=100,
        height_px=40,
        render_dpi=200,
        render_artifact_id=None,
        render_sha256=None,
        outcome="ok",
        atoms=atoms,
    )
    rev = DocumentRevision(
        document_id="doc", revision=1, source_sha256="a" * 64, text_stream_id="t", text="", pages=[page]
    )
    table = next(
        d
        for d in diagnose(rev, {}, {}, [{"critical": True, "evidence": [{"atom_id": "table-r0c0"}]}])
        if d.kind == "table_unread"
    )
    protected = [(tuple(c["box"]), c["text"]) for c in table.evidence["protected_cells"]]
    assert protected == [(first, "−16.20")]
    verdict = accept_table_cells(
        [first, second],
        1,
        [first, second],
        protected=protected,
        recognized=[(first, changed), (second, "10")],
    )
    assert not verdict.accepted
    assert verdict.reason == "existing_cell_text_changed"
    assert accept_table_cells(
        [first, second],
        1,
        [first, second],
        protected=protected,
        recognized=[(first, "−16.20"), (second, "10")],
    ).accepted


def test_word_evidence_in_another_cell_allows_local_line_fallback() -> None:
    first, second = (0.0, 0.0, 100.0, 20.0), (0.0, 20.0, 100.0, 40.0)

    def verdict(words: list[tuple[tuple[float, float, float, float], str]]) -> bool:
        return accept_table_cells(
            [first, second],
            1,
            [first, second],
            protected=[(first, "−16.20")],
            recognized=words,
            recognized_lines=[(first, "−16.20")],
        ).accepted

    assert verdict([(second, "10")])
    assert not verdict([(first, "16.20"), (second, "10")])


@pytest.mark.parametrize(
    ("mode", "engine", "e04", "e09", "expected"),
    [
        ("audit", "E04", "ok", "ok", True),
        ("audit", "E09", "ok", "ok", False),
        ("balanced", "E04", "ok", "ok", False),
        ("audit", "E04", "ok", "failed", False),
        ("audit", "E04", "failed", "ok", False),
    ],
)
def test_table_review_requires_paired_page_evidence(mode, engine, e04, e09, expected):
    from omniocr.repair.actions import table_review_only

    assert table_review_only(mode, engine, {"E04": {"status": e04}, "E09": {"status": e09}}) is expected
    assert not table_review_only(mode, engine, {})
