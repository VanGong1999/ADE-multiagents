from __future__ import annotations

import itertools
import random

import pytest
from tests.relations.helpers import HEADER, body, line, rev, table

from omniocr.relations import consistency
from omniocr.relations.builder import build_graph
from omniocr.relations.continuation import find_continuations
from omniocr.relations.entities import find_entities
from omniocr.relations.graph import Graph, GraphError, Node, node_id
from omniocr.relations.kv import hungarian, match
from omniocr.relations.table_header import resolve_all, unit_of
from omniocr.relations.xref import cn_int, resolve_xrefs

WIDTHS = [60, 260, 120, 120]


def _g() -> Graph:
    g = Graph("t1", "d", 1)
    for n in ("a", "b", "c"):
        g.add_node(Node(node_id("atom", n), "atom", n))
    g.add_node(Node(node_id("page", "0"), "page", "0", 0))
    return g


# ---------------------------------------------------------------- graph invariants


def test_graph_rejects_dangling_unknown_kind_and_self_edges() -> None:
    g = _g()
    with pytest.raises(GraphError) as e1:
        g.add_edge("contains", "atom:a", "atom:zzz", "r")
    assert e1.value.code == "DANGLING_ENDPOINT"
    with pytest.raises(GraphError) as e2:
        g.add_edge("likes", "atom:a", "atom:b", "r")
    assert e2.value.code == "UNKNOWN_EDGE_KIND"
    with pytest.raises(GraphError) as e3:
        g.add_edge("header_of", "atom:a", "atom:a", "r")
    assert e3.value.code == "SELF_EDGE"
    with pytest.raises(GraphError) as e4:
        g.add_edge("same_as", "atom:a", "atom:b", "r")
    assert e4.value.code == "ENDPOINT_KIND"


def test_containment_is_a_forest() -> None:
    g = _g()
    g.add_edge("contains", "page:0", "atom:a", "r")
    g.add_edge("contains", "atom:a", "atom:b", "r")
    with pytest.raises(GraphError) as multi:
        g.add_edge("contains", "page:0", "atom:b", "r")
    assert multi.value.code == "MULTIPLE_CONTAINERS"
    with pytest.raises(GraphError) as cyc:
        g.add_edge("contains", "atom:b", "atom:a", "r")
    assert cyc.value.code in ("CONTAINMENT_CYCLE", "MULTIPLE_CONTAINERS")
    g2 = _g()
    g2.add_edge("contains", "atom:a", "atom:b", "r")
    g2.add_edge("contains", "atom:b", "atom:c", "r")
    with pytest.raises(GraphError) as cyc2:
        g2.add_edge("contains", "atom:c", "atom:a", "r")
    assert cyc2.value.code == "CONTAINMENT_CYCLE"


def test_graph_round_trip_digest_graphml_and_bounded_subgraph() -> None:
    g = _g()
    g.add_edge("contains", "page:0", "atom:a", "r")
    g.add_edge("header_of", "atom:a", "atom:b", "r", evidence=("a", "b"))
    g.add_edge("header_of", "atom:a", "atom:c", "r")
    back = Graph.from_json(g.to_json())
    assert back.digest == g.digest
    with pytest.raises(GraphError) as again:
        back.add_edge("contains", "atom:b", "atom:a", "again")
    assert again.value.code == "MULTIPLE_CONTAINERS"  # parent index restored from JSON
    xml = g.to_graphml()
    assert xml.count("<edge ") == 3 and '<node id="atom:a">' in xml
    sub = g.subgraph("atom:b", 1, None, 10)
    assert set(sub.nodes) == {"atom:a", "atom:b"}
    with pytest.raises(GraphError) as big:
        g.subgraph("atom:a", 2, None, 2)
    assert big.value.code == "SUBGRAPH_TOO_LARGE"


# ---------------------------------------------------------------- assignment


def test_hungarian_matches_brute_force() -> None:
    rng = random.Random(7)
    for _ in range(40):
        n, m = rng.randint(1, 5), rng.randint(5, 7)
        cost = [[rng.uniform(0, 10) for _ in range(m)] for _ in range(n)]
        got = hungarian(cost)
        assert len(set(got)) == n
        best = min(sum(cost[i][p[i]] for i in range(n)) for p in itertools.permutations(range(m), n))
        assert sum(cost[i][got[i]] for i in range(n)) == pytest.approx(best)


def test_kv_inline_pairs_cover_label_and_value_spans() -> None:
    r = rev([[line(0, 1, "发票号码：12345678", 10, 10), line(0, 2, "备注说明文字没有冒号", 10, 40)]])
    res = match(r)
    assert len(res.pairs) == 1
    p = res.pairs[0]
    text = r.atom_index()["p0-l1"].text
    assert text[slice(*p.key_span)] == "发票号码" and text[slice(*p.value_span)] == "12345678"
    assert p.rule == "inline_separator"


def test_kv_assignment_right_and_below_and_unmatched_key() -> None:
    r = rev(
        [
            [
                line(0, 1, "开户行：", 10, 10, w=80),
                line(0, 2, "中国工商银行某支行", 120, 10),
                line(0, 3, "账号：", 10, 100, w=60),
                line(0, 4, "6222020000001234", 12, 126),
                line(0, 5, "联系人：", 500, 600, w=80),
            ]
        ]
    )
    res = match(r)
    pairs = {(p.key_atom, p.value_atom) for p in res.pairs}
    assert ("p0-l1", "p0-l2") in pairs and ("p0-l3", "p0-l4") in pairs
    assert res.unmatched_keys == ["p0-l5"]


def test_kv_near_tie_is_ambiguous_not_resolved() -> None:
    r = rev(
        [
            [
                line(0, 1, "金额：", 100, 100, w=60),
                line(0, 2, "100.00", 100, 130, w=60),  # below, gap 10
                line(0, 3, "200.00", 170, 100, w=60),  # right, gap 10/20=0.5 ... vs below 1.5
            ]
        ]
    )
    res = match(r)
    assert {(p.key_atom, p.value_atom) for p in res.pairs} == {("p0-l1", "p0-l3")}
    tie = rev(
        [
            [
                line(0, 1, "金额：", 100, 100, w=60),
                line(0, 2, "100.00", 162, 100),
                line(0, 3, "200.00", 162, 101),
            ]
        ]
    )
    res2 = match(tie)
    assert not res2.pairs and res2.ambiguous and res2.ambiguous[0]["key_atom"] == "p0-l1"


def test_kv_many_cardinality_takes_stacked_values_only_when_declared() -> None:
    atoms = [
        line(0, 1, "收件人", 10, 10, w=60),
        line(0, 2, "张三", 10, 40, w=60),
        line(0, 3, "李四", 10, 64, w=60),
    ]
    one = match(rev([atoms]), labels={"收件人"})
    assert [p.value_atom for p in one.pairs] == ["p0-l2"]
    many = match(rev([atoms]), labels={"收件人"}, many={"收件人"})
    assert [p.value_atom for p in many.pairs] == ["p0-l2", "p0-l3"]


# ---------------------------------------------------------------- tables


def test_header_paths_units_and_problems() -> None:
    r = rev([table(0, 0, 50, 100, WIDTHS, HEADER + body(2, 3))])
    (m,) = resolve_all(r.pages)
    assert m.header_rows == 2 and m.problems == []
    assert m.columns[2] == ("金额", "不含税") and m.columns[3] == ("金额", "税额")
    assert m.units == {2: "元", 3: "元"}
    data = m.cells["p0-tbl0-r2c2"]
    assert data.role == "data" and data.header_path == ("金额", "不含税") and data.unit == "元"
    assert unit_of("单位：万元") == "万元" and unit_of("名称(甲方)") is None
    holes = rev([table(0, 0, 50, 100, WIDTHS, [c for c in HEADER + body(2, 2) if c != HEADER[1]])])
    (h,) = resolve_all(holes.pages)
    assert {p["code"] for p in h.problems} == {"GRID_HOLES"}


def test_numeric_first_row_is_not_a_header() -> None:
    r = rev(
        [
            table(
                0,
                0,
                50,
                100,
                [100, 100],
                [{"row": 0, "col": 0, "text": "1"}, {"row": 0, "col": 1, "text": "2.5"}],
            )
        ]
    )
    (m,) = resolve_all(r.pages)
    assert m.header_rows == 0 and m.cells["p0-tbl0-r0c0"].role == "unknown"


def _two_pages(
    second_header: list[dict] | None, title: str | None, widths2: list[float] | None = None
) -> object:
    p0 = [line(0, 1, "货物明细", 50, 500), *table(0, 0, 50, 530, WIDTHS, HEADER + body(2, 10))]
    p1: list = []
    y = 60
    if title:
        p1.append(line(1, 1, title, 50, y))
    p1 += table(
        1,
        0,
        50,
        y + 30,
        widths2 or WIDTHS,
        (second_header if second_header is not None else []) + body(2 if second_header else 0, 3, first=11),
    )
    return rev([p0, p1])


def test_continuation_linked_on_repeated_header_and_cue() -> None:
    r = _two_pages(HEADER, "货物明细（续）")
    (d,) = find_continuations(r, resolve_all(r.pages))  # type: ignore[attr-defined]
    assert d.linked and d.reasons == [] and d.features["repeated_header"]
    r2 = _two_pages(None, "货物明细（续）")
    (d2,) = find_continuations(r2, resolve_all(r2.pages))  # type: ignore[attr-defined]
    assert d2.linked and d2.features["continuation_cue"]


def test_ocr_noisy_repeated_header_links_only_with_cue_and_one_misread() -> None:
    noisy = [
        dict(c, text="") if c["text"] == "序号" else dict(c, text="名杯") if c["text"] == "名称" else c
        for c in HEADER
    ]
    r = _two_pages(noisy, "货物明细（续）")
    (d,) = find_continuations(r, resolve_all(r.pages))  # type: ignore[attr-defined]
    assert d.linked and d.reasons == []
    assert d.features["header_ocr_tolerant"] and (
        d.features["header_conflict"],
        d.features["header_unread"],
    ) == (1, 1)
    r2 = _two_pages(noisy, None)
    (d2,) = find_continuations(r2, resolve_all(r2.pages))  # type: ignore[attr-defined]
    assert not d2.linked and "HEADER_DIFFERS" in d2.reasons
    two_misread = [dict(c, text="税金") if c["text"] == "税额" else c for c in noisy]
    r3 = _two_pages(two_misread, "货物明细（续）")
    (d3,) = find_continuations(r3, resolve_all(r3.pages))  # type: ignore[attr-defined]
    assert not d3.linked and "HEADER_DIFFERS" in d3.reasons


def test_continuation_blocked_by_unit_conflict_layout_and_title() -> None:
    other_unit = [dict(c, text="金额（万元）") if c["text"] == "金额（元）" else c for c in HEADER]
    r = _two_pages(other_unit, "货物明细（续）")
    (d,) = find_continuations(r, resolve_all(r.pages))  # type: ignore[attr-defined]
    assert not d.linked and "UNIT_CONFLICT:2" in d.reasons
    r2 = _two_pages(HEADER, "货物明细（续）", widths2=[160, 160, 120, 120])
    (d2,) = find_continuations(r2, resolve_all(r2.pages))  # type: ignore[attr-defined]
    assert not d2.linked and "COLUMN_WIDTHS_DIFFER" in d2.reasons
    r3 = _two_pages(None, "附表二 费用明细")
    (d3,) = find_continuations(r3, resolve_all(r3.pages))  # type: ignore[attr-defined]
    assert not d3.linked and {"NO_HEADER_OR_CUE", "DIFFERENT_TITLE"} <= set(d3.reasons)


# ---------------------------------------------------------------- cross references


def test_xref_sections_pages_footnotes_and_external_collection() -> None:
    assert cn_int("二十三") == 23 and cn_int("十") == 10 and cn_int("五") == 5
    r = rev(
        [
            [
                line(0, 1, "第五条 付款方式", 10, 10),
                line(0, 2, "具体见第五条及附件2，参照第2页，依据国办发〔2024〕12号①", 10, 40),
                line(0, 3, "未定义的第九条", 10, 70),
            ],
            [line(1, 1, "附件2：价格表", 10, 10), line(1, 2, "①注：含税价。", 10, 900)],
        ],
        labels={1: "2"},
    )
    xr = resolve_xrefs(r)
    keys = {s.key for s in xr.sections}
    assert {"article:5", "attachment:2"} <= keys
    by = {(x.kind, x.key): x for x in xr.references}
    assert by[("section", "article:5")].status == "resolved"
    assert by[("section", "attachment:2")].targets == ("p1-l1",)
    assert by[("page", "page:2")].targets == ("1",) and by[("page", "page:2")].reasons == ()
    assert by[("section", "article:9")].status == "unresolved"
    assert by[("footnote", "footnote:①")].targets == ("p1-l2",)
    ext = by[("external", "docno:国办发〔2024〕12号")]
    assert ext.status == "unresolved" and "NO_AUTHORIZED_COLLECTION" in ext.reasons
    coll = {
        "国办发〔2024〕12号": [
            {"tenant_id": "t1", "document_id": "x"},
            {"tenant_id": "t1", "document_id": "y"},
        ]
    }
    amb = {(x.kind, x.key): x for x in resolve_xrefs(r, coll).references}
    assert amb[("external", "docno:国办发〔2024〕12号")].status == "ambiguous"


def test_page_reference_without_printed_labels_is_flagged() -> None:
    r = rev([[line(0, 1, "详见第2页", 10, 10)], [line(1, 1, "正文", 10, 10)]])
    (ref,) = [x for x in resolve_xrefs(r).references if x.kind == "page"]
    assert ref.targets == ("1",) and ref.reasons == ("PRINTED_LABEL_UNKNOWN",)
    r2 = rev([[line(0, 1, "详见第9页", 10, 10)]])
    (ref2,) = [x for x in resolve_xrefs(r2).references if x.kind == "page"]
    assert ref2.status == "unresolved"


# ---------------------------------------------------------------- entities


def _f(name: str, raw: str, atom: str) -> dict:
    return {"name": name, "schema_path": name, "raw": raw, "evidence": [{"atom_id": atom}]}


def test_entities_merge_only_on_identifier() -> None:
    uscc = "91110000MA01ABCD2X"
    r = rev(
        [
            [
                line(0, 1, "甲方：星辰科技有限公司", 10, 10),
                line(0, 2, f"统一社会信用代码：{uscc}", 10, 40),
                line(0, 3, "乙方：星辰科技有限公司", 10, 70),
            ]
        ]
    )
    roles = {"buyer": "buyer", "seller": "seller"}
    res = find_entities(
        r, [_f("buyer", "星辰科技有限公司", "p0-l1"), _f("seller", "星辰科技有限公司", "p0-l3")], roles
    )
    assert res.same_as == [] and res.name_collisions == [("m-buyer", "m-seller")]
    res2 = find_entities(
        r, [_f("buyer", "星辰科技有限公司", "p0-l2"), _f("seller", "星辰科技(北京)有限公司", "p0-l2")], roles
    )
    assert ("m-buyer", "m-seller", "same_identifier") in res2.same_as


# ---------------------------------------------------------------- consistency and builder


def test_builder_and_consistency_on_clean_document() -> None:
    r = _two_pages(HEADER, "货物明细（续）")
    g, rep = build_graph(r, "t1")  # type: ignore[arg-type]
    kinds = {e.kind for e in g.edges.values()}
    assert {"contains", "header_of", "continues"} <= kinds
    assert all(e.status == "proposed" for e in g.edges.values())
    assert rep.findings == [] and rep.skipped == []
    hdr = [e for e in g.edges.values() if e.kind == "header_of" and e.src == "atom:p0-tbl0-r0c2"]
    assert {e.dst for e in hdr} == {f"atom:p0-tbl0-r{r_}c{c}" for r_ in range(2, 12) for c in (2, 3)}


def test_consistency_flags_each_violation() -> None:
    r = _two_pages(HEADER, "货物明细（续）")
    g, _ = build_graph(r, "t1")  # type: ignore[arg-type]
    g.add_node(Node("atom:orphan", "atom", "orphan"))
    g.add_node(Node("span:bad", "span", "p0-l1#0-99", 0, "", {"atom_id": "p0-l1", "start": 0, "end": 99}))
    g.add_edge("header_of", "atom:p0-tbl0-r0c0", "atom:p0-tbl0-r2c3", "manual")
    g.add_edge("continues", "atom:p0-tbl0", "atom:p1-l1", "manual")
    g.add_node(Node("field:a", "field", "a", attrs={"normalized": "1"}))
    g.add_node(Node("field:b", "field", "b", attrs={"normalized": "2"}))
    g.add_edge("evidence_of", "atom:p0-l1", "field:a", "f")
    g.add_edge("evidence_of", "atom:p0-l1", "field:b", "f")
    g.add_node(Node("external:x", "external", "x", attrs={"targets": ["other/doc"]}))
    g.add_edge("refers_to", "atom:p0-l1", "external:x", "x")
    from omniocr.relations.graph import Edge, edge_id

    cyc = Edge(
        edge_id("contains", "atom:p0-tbl0-r2c0", "atom:p0-tbl0"),
        "contains",
        "atom:p0-tbl0-r2c0",
        "atom:p0-tbl0",
        "forged",
    )
    g.edges[cyc.edge_id] = cyc  # bypasses add_edge, like a tampered stored revision
    lens = {a.atom_id: len(a.text) for a in r.atom_index().values()}  # type: ignore[attr-defined]
    found = {f.check for f in consistency.check(g, lens)}
    assert found == {
        "orphan",
        "illegal_span",
        "header_mismatch",
        "cardinality",
        "conflicting_fields",
        "cross_tenant",
        "containment_cycle",
    }


def test_invalidate_marks_touching_edges_stale_and_keeps_them() -> None:
    r = _two_pages(HEADER, "货物明细（续）")
    g, _ = build_graph(r, "t1")  # type: ignore[arg-type]
    n = len(g.edges)
    stale = consistency.invalidate(g, {"p0-tbl0-r0c2"})
    assert stale and len(g.edges) == n
    assert all(g.edges[e].status == "stale" for e in stale)
    assert all("ATOM_CHANGED" in g.edges[e].reasons for e in stale)
    assert consistency.invalidate(g, {"p0-tbl0-r0c2"}) == []


@pytest.mark.parametrize("title", ["手续费", "Discontinued products", "持续服务费"])
def test_incidental_words_do_not_join_headerless_tables(title):
    r = _two_pages(None, title)
    (d,) = find_continuations(r, resolve_all(r.pages))  # type: ignore[attr-defined]
    assert not d.linked and not d.features["continuation_cue"]


def test_noisy_match_cannot_hide_an_unrecognized_header_qualifier():
    first = [dict(c, text="名称(甲方)") if c["text"] == "名称" else c for c in HEADER]
    second = [dict(c, text="名称(乙方)") if c["text"] == "名称" else c for c in HEADER]
    r = rev(
        [
            [*table(0, 0, 50, 530, WIDTHS, first + body(2, 10))],
            [line(1, 1, "货物明细（续）", 50, 60), *table(1, 0, 50, 90, WIDTHS, second + body(2, 3))],
        ]
    )
    models = resolve_all(r.pages)
    assert models[0].columns[1] == ("名称(甲方)",)
    (d,) = find_continuations(r, models)
    assert not d.linked and "QUALIFIER_CONFLICT:1" in d.reasons


def test_merged_data_cell_cannot_inherit_first_of_two_different_units():
    cells = [
        {"row": 0, "col": 0, "text": "净重(kg)"},
        {"row": 0, "col": 1, "text": "净重(吨)"},
        {"row": 1, "col": 0, "text": "5", "col_span": 2},
    ]
    r = rev([table(0, 0, 50, 100, [100, 100], cells)])
    (m,) = resolve_all(r.pages)
    item = m.cells["p0-tbl0-r1c0"]
    assert item.unit is None and item.role == "unknown"


@pytest.mark.parametrize("groups", [("2024", "2025"), ("采购一部", "采购二部")])
def test_grouped_headers_with_no_vertical_merge(groups):
    cells = [{"row": 0, "col": 2 * i, "col_span": 2, "text": text} for i, text in enumerate(groups)]
    cells.extend({"row": 1, "col": i, "text": text} for i, text in enumerate(["预算(万元)", "实付(元)"] * 2))
    cells.extend({"row": 2, "col": i, "text": "100"} for i in range(4))
    r = rev([table(0, 0, 50, 100, WIDTHS, cells)])
    [m] = resolve_all(r.pages)
    assert m.header_rows == 2
    assert m.columns[3] == (groups[1], "实付") and m.units[3] == "元"
    assert m.columns[0] == (groups[0], "预算") and m.units[0] == "万元"
    g, _ = build_graph(r, "t1")
    assert len([e for e in g.edges.values() if e.kind == "header_of"]) == 8


def test_no_header_edge_for_merged_value_across_conflicting_units():
    cells = [
        {"row": 0, "col": 0, "text": "金额(元)"},
        {"row": 0, "col": 1, "text": "金额(万元)"},
        {"row": 1, "col": 0, "text": "5", "col_span": 2},
    ]
    r = rev([table(0, 0, 50, 100, [100, 100], cells)])
    g, _ = build_graph(r, "t1")
    assert not any(e.kind == "header_of" for e in g.edges.values())
    g.add_edge("header_of", "atom:p0-tbl0-r0c0", "atom:p0-tbl0-r1c0", "manual")
    assert any(f.check == "header_mismatch" for f in consistency.check(g))


def test_year_difference_must_not_be_treated_as_a_typo_on_continued_table():
    def labels(year):
        return [dict(c, text=f"{year}年税额") if c["text"] == "税额" else c for c in HEADER]

    r = rev(
        [
            table(0, 0, 50, 530, WIDTHS, labels(2024) + body(2, 10)),
            [line(1, 1, "货物明细（续）", 50, 60), *table(1, 0, 50, 90, WIDTHS, labels(2025) + body(2, 3))],
        ]
    )
    [decision] = find_continuations(r, resolve_all(r.pages))
    assert not decision.linked and "HEADER_NUMBER_CONFLICT:3" in decision.reasons


@pytest.mark.parametrize(
    "heading,children", [("100", ["数量", "单价"]), ("2024", ["30", "20"]), ("2024", ["项目", "项目"])]
)
def test_no_group_inference_from_quantities_or_indistinct_children(heading, children):
    cells = [{"row": 0, "col": 2 * i, "col_span": 2, "text": heading} for i in range(2)]
    cells.extend({"row": 1, "col": i, "text": text} for i, text in enumerate(children * 2))
    cells.extend({"row": 2, "col": i, "text": "100"} for i in range(4))
    [model] = resolve_all(rev([table(0, 0, 50, 100, WIDTHS, cells)]).pages)
    assert model.header_rows == 0
