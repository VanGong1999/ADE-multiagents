"""FR-32.2: row source identity across pages, broken rows, wrong merges and row-level metrics."""

from __future__ import annotations

import json
from typing import Any

from tests.relations.helpers import HEADER, body, line, rev, table
from tests.unit.extraction_helpers import page_artifacts

from omniocr.domain.ids import TenantScope
from omniocr.domain.ir import Candidate, DocumentRevision
from omniocr.extraction.engine import ExtractionEngine
from omniocr.extraction.long_tables import index_tables, row_metrics
from omniocr.extraction.providers import ProposeEnv, RulesProvider, ScriptedTextLLM
from omniocr.schema.compiler import compile_schema
from omniocr.schema.templates import TEMPLATES

WIDTHS = [60, 260, 120, 120]
ENV = ProposeEnv(TenantScope("ten_x", "ws_x", "pr_x", frozenset({"operator"})), lambda b: "art_ctx")
INVOICE = compile_schema(TEMPLATES["vat_invoice"])


NAMED = [dict(c, text="货物或应税劳务、服务名称") if c["text"] == "名称" else c for c in HEADER]


def _two_pages(second: list[dict[str, Any]]) -> Any:
    p0 = [line(0, 1, "货物明细", 50, 500), *table(0, 0, 50, 530, WIDTHS, NAMED + body(2, 10))]
    p1 = [line(1, 1, "货物明细（续）", 50, 60), *table(1, 0, 50, 90, WIDTHS, NAMED + second)]
    return rev([p0, p1])


def test_row_metrics_counts_identical_rows_separately() -> None:
    a, b, c = ("螺栓", "1.00"), ("螺母", "2.00"), ("垫片", "3.00")
    perfect = row_metrics([a, a, b], [a, a, b])
    assert (
        perfect["matched"] == 3
        and perfect["missing"] == perfect["duplicates"] == perfect["order_errors"] == 0
    )
    merged = row_metrics([a, b], [a, a, b])  # two identical rows folded into one
    assert merged["missing"] == 1 and merged["row_recall"] == round(2 / 3, 6)
    dup = row_metrics([a, b, b, c], [a, b, c])
    assert dup["duplicates"] == 1 and dup["inserted"] == 0 and dup["missing"] == 0
    ins = row_metrics([a, ("幻觉", "9.99"), b], [a, b])
    assert ins["inserted"] == 1 and ins["row_precision"] == round(2 / 3, 6)
    swapped = row_metrics([b, a, c], [a, b, c])
    assert swapped["order_errors"] == 1 and swapped["missing"] == 0
    empty = row_metrics([], [])
    assert empty["row_recall"] is None and empty["row_precision"] is None


def test_logical_table_numbers_rows_across_pages_and_skips_repeated_header() -> None:
    r = _two_pages(body(2, 3, first=11))
    idx = index_tables(r)
    (lt,) = idx.tables
    assert lt.segments == ["p0-tbl0", "p1-tbl0"]
    assert [x.ordinal for x in lt.rows] == list(range(13))
    assert (lt.rows[10].table_id, lt.rows[10].row) == ("p1-tbl0", 2)
    assert "p1-tbl0-r0c2" in idx.header_cells and "p1-tbl0-r1c3-l0" in idx.header_cells
    assert not any(x.broken_from_previous for x in lt.rows)


def test_unlinked_table_starts_its_own_logical_table_with_reasons() -> None:
    other = [dict(c, text="金额（万元）") if c["text"] == "金额（元）" else c for c in HEADER]
    p0 = [*table(0, 0, 50, 530, WIDTHS, HEADER + body(2, 10))]
    p1 = [line(1, 1, "货物明细（续）", 50, 60), *table(1, 0, 50, 90, WIDTHS, other + body(2, 2, first=11))]
    idx = index_tables(rev([p0, p1]))
    assert [lt.segments for lt in idx.tables] == [["p0-tbl0"], ["p1-tbl0"]]
    assert "UNIT_CONFLICT:2" in idx.tables[1].continuation_reasons["p1-tbl0"]


def test_row_broken_across_page_is_flagged_not_glued() -> None:
    broken = [
        {"row": 2, "col": 0, "text": ""},
        {"row": 2, "col": 1, "text": "（规格续）"},
        {"row": 2, "col": 2, "text": ""},
        {"row": 2, "col": 3, "text": ""},
        *body(3, 2, first=11),
    ]
    idx = index_tables(_two_pages(broken))
    (lt,) = idx.tables
    flagged = [x for x in lt.rows if x.broken_from_previous]
    assert [(x.table_id, x.row) for x in flagged] == [("p1-tbl0", 2)]
    assert len(lt.rows) == 13  # kept as its own source row


def _reply(*fields: dict[str, Any]) -> bytes:
    return json.dumps({"fields": list(fields)}, ensure_ascii=False).encode()


def test_rules_items_carry_row_sources_and_wrong_merge_is_flagged() -> None:
    r = _two_pages(body(2, 3, first=11))
    out = ExtractionEngine(INVOICE, [RulesProvider()]).run(r, page_artifacts(r), ENV)
    arr = out.arrays["line_items"]
    assert arr["items"] == 13 and arr["source_rows"] == 13 and arr["items_without_row"] == 0
    assert arr["row_flags"] == {}
    names = [f for f in out.fields if f["schema_path"] == "line_items[].name"]
    assert [f["normalized"] for f in names] == [f"货物{i}" for i in range(1, 14)]
    assert [f["item"]["rows"] for f in names][10] == ["p1-tbl0:r2"]
    assert [f["item"]["logical"][0][1] for f in names] == list(range(13))
    amounts = [f for f in out.fields if f["schema_path"] == "line_items[].amount"]
    assert amounts[0]["normalized"] == "100.00"  # the 不含税 column, not the 税额 column

    def respond(prompt: str, ch: Any, focus: tuple[str, ...]) -> bytes:
        return _reply(
            {"path": "line_items[0].name", "value": "货物1", "atoms": ["p0-tbl0-r2c1"]},
            {"path": "line_items[0].amount", "value": "101.00", "atoms": ["p0-tbl0-r3c2"]},
        )

    out2 = ExtractionEngine(INVOICE, [ScriptedTextLLM(respond)]).run(r, page_artifacts(r), ENV)
    (wrong,) = [f for f in out2.fields if f["schema_path"] == "line_items[].name"]
    assert "ITEM_SPANS_ROWS" in wrong["reasons"] and wrong["disposition"] != "accepted"
    assert out2.arrays["line_items"]["row_flags"]["ITEM_SPANS_ROWS"] == 1


def test_unread_rows_do_not_shift_later_item_amounts() -> None:
    data = [
        dict(cell, text="") if cell["row"] in (2, 4) and cell["col"] in (1, 2) else cell
        for cell in body(2, 4)
    ]
    r = rev([table(0, 0, 50, 80, WIDTHS, NAMED + data)])
    out = ExtractionEngine(INVOICE, [RulesProvider()]).run(r, page_artifacts(r), ENV)
    amounts = [f for f in out.fields if f["schema_path"] == "line_items[].amount"]
    assert [(f["name"], f["normalized"]) for f in amounts] == [
        ("line_items[1].amount", "101.00"),
        ("line_items[3].amount", "103.00"),
    ]
    assert all(f["item"]["index"] == f["item"]["logical"][0][1] for f in amounts)
    assert all("SOURCE_ROW_GAP" in f["reasons"] for f in amounts)
    assert out.arrays["line_items"]["items"] == 2


def test_invoice_header_dropped_separator_preserves_value_and_source() -> None:
    for label, expected in [
        ("货物或应税劳务服务名称", "货物1"),
        ("货物或应税劳务，服务名称", "货物1"),
        ("服务名称", None),
        ("货物或应税劳务服务名称说明", None),
    ]:
        header = [dict(c, text=label) if c["text"] == "名称" else c for c in HEADER]
        r = rev([table(0, 0, 50, 80, WIDTHS, header + body(2, 1))])
        out = ExtractionEngine(INVOICE, [RulesProvider()]).run(r, page_artifacts(r), ENV)
        name = next(f for f in out.fields if f["name"] == "line_items[0].name")
        assert name["normalized"] == expected
        assert label in r.text
        if expected:
            assert name["raw"] == expected and name["evidence"]


def test_invoice_party_cells_require_adjacent_matched_vertical_labels() -> None:
    texts = [
        "购买方信息",
        "名称:甲公司纳税人识别号:918031163491757212",
        "销售方信息",
        "名称:乙公司统一社会信用代码:919508800010962748",
    ]
    cells = [{"row": 0, "col": i, "text": text} for i, text in enumerate(texts)]
    atoms = [a for a in table(0, 0, 30, 90, [30, 300, 30, 300], cells, row_h=100) if a.kind != "line"]
    for agreed in (False, True):
        atoms[0].attributes["grid_agreement"] = agreed
        data = rev([atoms]).model_dump()
        for cell in data["pages"][0]["atoms"]:
            if cell["kind"] != "cell":
                continue
            cid = "candidate-" + cell["atom_id"]
            cell["candidate_ids"] = [cid]
            cell["attributes"]["content"] = "text"
            data["candidates"].append(
                Candidate(
                    candidate_id=cid,
                    page_index=0,
                    engine_id="E01",
                    engine_version="test",
                    attempt_id="a",
                    text=cell["text"],
                    granularity="cell",
                    localization="unavailable",
                    polygon=None,
                    native_scores=[],
                ).model_dump()
            )
        r = DocumentRevision.model_validate(data)
        out = ExtractionEngine(INVOICE, [RulesProvider()]).run(r, page_artifacts(r), ENV)
        names = {f["name"]: f["raw"] for f in out.fields if f["name"] in {"buyer_name", "seller_name"}}
        assert names == {
            "buyer_name": "甲公司" if agreed else None,
            "seller_name": "乙公司" if agreed else None,
        }
