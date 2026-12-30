"""FR-04: typed region graph with hierarchy and reading-order edges, XY-cut for columns, cycle
degradation, source conflict resolution, header/footer/page-number roles, unlocalized regions without
guessed boxes, ruled tables with cross-page linkage and safe exports - plus the pipeline artifact."""

from __future__ import annotations

import json

import pytest
from sqlalchemy import select
from tests.integration.test_fr02_inputs import _result

from omniocr.cv import fixtures as fx
from omniocr.cv.registry import REGISTRY
from omniocr.data_factory.synth import generate
from omniocr.layout.graph import LayoutRegion, RegionGraph, merge_sources, xy_cut_order
from omniocr.layout.heuristics import LineIn, page_layouts
from omniocr.layout.tables import (
    Cell,
    Table,
    assign_text,
    from_grid,
    link_continuations,
    to_html,
    to_markdown,
)
from omniocr.storage.models import Artifact
from omniocr.storage.repo import Repo

pytestmark = pytest.mark.integration


def R(rid: str, box, kind: str = "paragraph", source: str = "heuristic", **kw) -> LayoutRegion:  # type: ignore[no-untyped-def]
    return LayoutRegion(rid, 0, kind, box, source, **kw)


def test_two_columns_under_a_full_width_title() -> None:
    regions = [
        R("right1", (420, 120, 760, 300)),
        R("title", (40, 30, 760, 80), "title"),
        R("left2", (40, 320, 380, 500)),
        R("left1", (40, 120, 380, 300)),
        R("right2", (420, 320, 760, 500)),
        R("nobox", None, "unknown"),
    ]
    assert xy_cut_order(regions) == ["title", "left1", "left2", "right1", "right2", "nobox"]


def test_edges_win_and_cycles_degrade_visibly() -> None:
    regions = [R("a", (0, 0, 10, 10)), R("b", (0, 20, 10, 30)), R("c", (0, 40, 10, 50))]
    g = RegionGraph(0, regions, edges=[("c", "a")])
    assert g.reading_order() == ["b", "c", "a"] and not g.flags
    cyc = RegionGraph(0, regions, edges=[("a", "b"), ("b", "c"), ("c", "a")])
    assert cyc.reading_order() == ["a", "b", "c"] and cyc.flags == ["reading_order_cycle"]


def test_region_contract() -> None:
    with pytest.raises(ValueError):
        R("x", None, "sidebar")
    with pytest.raises(ValueError):
        R("x", None, source="vlm_guess")
    with pytest.raises(ValueError):
        R("x", None, confidence=1.5)
    r = R("x", None, confidence=None)
    assert r.localization == "unlocalized" and r.to_json()["polygon"] is None


def test_source_conflicts_keep_priority_and_alternatives() -> None:
    eng = R("e", (0, 0, 100, 50), "table", "layout_engine", confidence=0.8)
    heu = R("h", (2, 1, 100, 50), "paragraph", "heuristic", atom_ids=["a1"])
    cell = R("c", (10, 10, 40, 30), "cell", "layout_engine")
    g = merge_sources(0, [heu, cell, eng])
    kept = {r.region_id: r for r in g.regions}
    assert set(kept) == {"e", "c"}
    assert kept["e"].type == "table" and kept["e"].flags == ["type_conflict"]
    assert kept["e"].alternatives == [{"type": "paragraph", "source": "heuristic", "confidence": None}]
    assert kept["e"].atom_ids == ["a1"]  # atoms of the losing region are not lost
    assert kept["c"].parent_id == "e"


def test_headers_footers_page_numbers_and_unlocalized_lines() -> None:
    pages = []
    for i in range(3):
        pages.append(
            (
                i,
                1000.0,
                [
                    LineIn(f"h{i}", "某某集团有限公司 内部资料", (50, 20, 500, 50)),
                    LineIn(f"b{i}a", f"正文第{i}页第一行", (50, 200, 600, 230)),
                    LineIn(f"b{i}b", "正文第二行", (50, 240, 600, 270)),
                    LineIn(f"n{i}", f"第 {i + 1} 页 / 共 3 页", (280, 960, 420, 990)),
                    LineIn(f"x{i}", "无坐标文本", None),
                ],
            )
        )
    graphs = page_layouts(pages)
    for g in graphs:
        kinds = {r.type: r for r in g.regions}
        assert {"header", "page_number", "paragraph", "unknown"} <= set(kinds)
        assert kinds["unknown"].box is None
        atoms = [a for r in g.regions for a in r.atom_ids]
        assert sorted(atoms) == sorted(set(atoms)) and len(atoms) == 5  # every line exactly once
        assert len(g.reading_order()) == len([r for r in g.regions if r.parent_id is None])
    single = page_layouts([(0, 1000.0, [LineIn("h", "某某集团有限公司 内部资料", (50, 20, 500, 50))])])
    assert single[0].regions[0].type == "line"  # one page: a top line is not assumed to be a header


def test_ruled_table_cells_text_and_exports() -> None:
    op = REGISTRY["CV24"].operator
    assert op is not None
    v = op.apply(fx.grid_table(rows=3, cols=2))
    t = from_grid("t1", 0, v.annotations["cells"])
    assert (t.n_rows, t.n_cols) == (3, 2) and t.spans == "unverified"
    c00 = next(c for c in t.cells if (c.row, c.col) == (0, 0))
    assert c00.box is not None
    x0, y0, x1, y1 = c00.box
    straddle = assign_text(
        t,
        [
            ("a1", "A&B <x>", (x0 + 5, y0 + 5, x1 - 5, y1 - 5)),
            ("a2", "wide", (x0 + 5, y0 + 5, x1 + 330, y1 - 5)),
        ],
    )
    assert straddle == ["a2"] and t.warnings == ["straddling_text:1"]
    assert c00.content == "A&B <x>" and all(c.content is None for c in t.cells if c is not c00)
    html = to_html(t)
    assert "A&amp;B &lt;x&gt;" in html and "<x>" not in html
    md, warn = to_markdown(t)
    assert md is not None and md.splitlines()[1] == "|---|---|" and warn == []
    t.cells[0].colspan = 2
    assert to_markdown(t) == (None, ["markdown_degraded:spans"])
    assert 'colspan="2"' in to_html(t)


def test_cross_page_table_linkage() -> None:
    def tab(tid: str, page: int, rows: list[list[str]]) -> Table:
        return Table(
            tid,
            page,
            [Cell(r, c, None, v) for r, row in enumerate(rows) for c, v in enumerate(row)],
        )

    a = tab("a", 0, [["日期", "金额"], ["01-02", "10.00"]])
    b = tab("b", 1, [["日期", "金额"], ["01-03", "12.00"]])
    c = tab("c", 2, [["01-04", "13.00"]])
    d = tab("d", 3, [["名称", "数量", "单价"]])
    link_continuations([a, b, c, d])
    assert b.continues_from == "a" and "repeated_header_row" in b.warnings
    assert c.continues_from == "b" and d.continues_from is None


def test_pipeline_writes_layout_graph(app) -> None:  # type: ignore[no-untyped-def]
    res = app.submit(generate(13, pages=2), "k")
    app.ctx.runner().run_until_idle()
    rec = _result(app, res.job_id, "reconcile")
    with app.ctx.db.tenant_session(app.a.scope) as s:
        art = s.execute(select(Artifact).where(Artifact.id == rec["layout_artifact_id"])).scalar_one()
        assert art.kind == "layout_graph"
        _, blob = app.ctx.store.read(Repo(s, app.a.scope), art.id, include_hidden=True)
    graphs = json.loads(blob)
    assert [g["page_index"] for g in graphs] == [0, 1]
    for g in graphs:
        top = [r["region_id"] for r in g["regions"] if r["parent_id"] is None]
        assert sorted(g["reading_order"]) == sorted(top)
        assert all(r["source"] == "heuristic" and r["confidence"] is None for r in g["regions"])
