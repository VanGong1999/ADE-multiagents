"""Contract checks from the ADE audit, independent of the recognition engine."""

import json

import pytest

from omniocr.exports.formats import render_html, render_jsonl, render_txt
from omniocr.exports.projection import ParseProjection, project
from omniocr.exports.retrieval import retrieve
from omniocr.exports.service import render_markdown
from omniocr.extraction.synthetic import Builder, Table
from omniocr.operations.classify import HEADING, PageClass, sections, split


def mixed():
    doc = Builder([["第一部分 付款", "Invoice 123", "obsolete"]]).build().model_dump(mode="json")
    atoms = doc["pages"][0]["atoms"]
    atoms[:] = [a for a in atoms if a["kind"] != "word"]
    atoms[0]["text"] = "Container"
    atoms[1].update(kind="block", parent_id=None, granularity="block", attributes={"text_unit": True})
    atoms[3]["attributes"]["superseded_by"] = atoms[2]["atom_id"]
    return {"document": doc, "fields": []}


def test_mixed_paragraph_roundtrip_preserves_granularity_and_order(tmp_path):
    bundle = mixed()
    page = project(bundle, ParseProjection(), 1)["pages"][0]
    assert page["text"] == "第一部分 付款\nInvoice 123"
    assert [(a["granularity"], a["text"]) for a in page["grounding"]] == [
        ("block", "第一部分 付款"),
        ("line", "Invoice 123"),
    ]
    for render in (render_txt, render_html, render_markdown):
        text = render(bundle).decode()
        assert text.count("第一部分") == text.count("Invoice") == 1
        assert text.index("第一部分") < text.index("Invoice")
        assert "Container" not in text and "obsolete" not in text
    out = tmp_path / "chunks.jsonl"
    out.write_bytes(render_jsonl(bundle))
    parts = [json.loads(line) for line in out.read_text().splitlines()]
    assert [q["kind"] for q in parts] == ["block", "line"]
    assert parts[1]["heading_ancestry"] == ["第一部分 付款"]
    assert parts[0]["source_span"] == [0, len("第一部分 付款")]
    assert retrieve([out], "付款", review_only=True)["hits"][0]["chunk_id"] == parts[0]["chunk_id"]
    assert "付款" not in json.dumps(
        project(bundle, ParseProjection(), 1, frozenset({"block"})), ensure_ascii=False
    )


@pytest.mark.parametrize("fmt", ["markdown", "html", "json"])
def test_structure_without_text_keeps_empty_grid(fmt):
    bundle = {"document": Builder([[Table([["HiddenCell", "OtherText"]])]]).build().model_dump(mode="json")}
    for atom in bundle["document"]["pages"][0]["atoms"]:
        if atom["kind"] == "cell":
            atom["text"] = ["HiddenCell", "OtherText"][atom["attributes"]["col"]]
    page = project(bundle, ParseProjection(include_text=False, table_format=fmt), 1)["pages"][0]
    assert "HiddenCell" not in str(page) and "OtherText" not in str(page)
    assert "text" not in page and page["tables"]
    grid = next(iter(page["tables"].values()))
    if fmt == "json":
        assert len(grid) == 2 and grid[1]["col"] == 1 and grid[1]["text"] is None
    elif fmt == "html":
        assert grid.count("<td>") == 2
    else:
        assert grid.count("---") == 2
    assert "HiddenCell" in str(project(bundle, ParseProjection(table_format=fmt), 1))


def test_chinese_part_is_not_a_minute_or_fraction():
    rev = Builder([["第一部分 项目", "第一节 目的", "第一分钟", "第二分队", "第三部分 交付"]]).build()
    heads, cut = sections(rev)
    assert not cut
    assert [(h["marker"], h["level"]) for h in heads] == [("第一部分", 1), ("第一节", 2), ("第三部分", 1)]
    assert not HEADING.match("第5分钟")


def test_split_never_fabricates_missing_pages():
    pages = [PageClass(i, None, 0, {}, "NO_SIGNAL") for i in (0, 2, 4)]
    assert [(r.start, r.end) for r in split(pages)] == [(0, 1), (2, 3), (4, 5)]
    pages[0] = PageClass(0, "contract", 1, {}, None)
    assert split(pages)[0].inherited_pages == []
    with pytest.raises(ValueError):
        split(pages[::-1])
    with pytest.raises(ValueError):
        split([pages[0], pages[0]])


def test_direct_table_cells_in_plain_transcript_once_without_leaking_filtered_tables():
    bundle = mixed()
    doc = bundle["document"]
    atoms = doc["pages"][0]["atoms"]
    cell = atoms[2]
    cell["candidate_ids"] = ["provider-cell"]
    cell.update(
        kind="cell", granularity="cell", parent_id="table", attributes=dict(content="text", row=0, col=0)
    )
    atoms.append(
        dict(
            atoms[0], kind="table", atom_id="table", parent_id=None, text="", attributes=dict(rows=1, cols=1)
        )
    )
    for render in (render_txt, render_markdown, render_html):
        assert render(bundle).decode().count("Invoice 123") == 1
    assert project(bundle, ParseProjection(), 1)["pages"][0]["text"] == "第一部分 付款\nInvoice 123"
    assert "Invoice" not in project(bundle, ParseProjection(block_kinds=["block"]), 1)["pages"][0]["text"]
    atoms.append(dict(cell, kind="line", atom_id="inner", parent_id=cell["atom_id"], granularity="line"))
    assert render_txt(bundle).decode().count("Invoice 123") == 1
