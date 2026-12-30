"""Local retrieval consumes the same strict JSONL produced by the export service."""

import json

import pytest

from omniocr.cli.main import main
from omniocr.exports.formats import render_jsonl


def sample():
    lines = ["采购合同", "采购合同金额 001.20", "Purchase order A123"]
    atoms = [
        dict(atom_id="b", kind="block", parent_id=None, page_index=0, reading_order=0, granularity="block")
    ]
    for i, text in enumerate(lines):
        atoms.append(
            dict(
                atom_id=f"l{i}",
                kind="line",
                parent_id="b",
                page_index=0,
                reading_order=i + 1,
                granularity="line",
                text=text,
                disposition="accepted" if i != 1 else "needs_review",
            )
        )
    page = dict(
        page_index=0,
        width_px=None,
        height_px=None,
        render_dpi=None,
        render_artifact_id=None,
        render_sha256=None,
        outcome="ok",
        atoms=atoms,
    )
    doc = dict(
        document_id="d",
        revision=1,
        source_sha256="a" * 64,
        text_stream_id="s",
        text="\n".join(lines),
        pages=[page],
    )
    return render_jsonl({"document": doc})


def test_local_search_retains_source_and_separates_review(tmp_path, capsys):
    path = tmp_path / "export.jsonl"
    path.write_bytes(sample())
    cmd = ["retrieve", str(path), str(path), "--query", "采购合同金额"]
    assert main(cmd) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["excluded"] == 1 and [h["index_key"] for h in result["hits"]] == ["d/r1/l0"]
    assert main([*cmd, "--review-only"]) == 0
    (row,) = json.loads(capsys.readouterr().out)["hits"]
    assert row["text"] == "采购合同金额 001.20" and row["requires_review"]
    assert row["source_sha256"] == "a" * 64 and row["page_number"] == 1 and row["region"]["bbox"] is None
    assert main(["retrieve", str(path), "--query", "purchase A123"]) == 0
    assert json.loads(capsys.readouterr().out)["hits"][0]["text"] == "Purchase order A123"


@pytest.mark.parametrize("fault", ["text", "scope", "revision", "duplicate", "malformed"])
def test_local_search_rejects_inconsistent_exports(tmp_path, capsys, fault):
    path = tmp_path / "export.jsonl"
    raw = sample()
    c = json.loads(raw.splitlines()[0])
    if fault == "text":
        c["text"] = "forged"
    if fault == "scope":
        del c["requires_review"]
    if fault == "duplicate":
        c["page_number"] = 2
    if fault == "revision":
        c.update(revision=2, index_key="d/r2/l0")
    path.write_bytes(raw + (b"{" if fault == "malformed" else json.dumps(c).encode()))
    assert main(["retrieve", str(path), "--query", "采购"]) == 2
    assert json.loads(capsys.readouterr().out) == {"error": "INVALID_RETRIEVAL_INPUT"}


def test_table_hits_retain_duplicate_cell_locations_and_drop_conflicting_coordinates(tmp_path):
    from omniocr.exports.retrieval import retrieve
    from omniocr.extraction.synthetic import Builder, Table

    doc = (
        Builder([[Table([["Item", "Price"], ["A", "19.50"], ["B", "19.50"]])]])
        .build()
        .model_dump(mode="json")
    )
    cells = [a for a in doc["pages"][0]["atoms"] if a["kind"] == "cell"]
    for cell, value in zip(cells, ["Item", "Price", "A", "19.50", "B", "19.50"], strict=True):
        cell["text"] = value
    row = next(
        json.loads(line)
        for line in render_jsonl({"document": doc}).splitlines()
        if json.loads(line)["kind"] == "table"
    )
    path = tmp_path / "table.jsonl"

    def search():
        path.write_text(json.dumps(row))
        return retrieve([path], "19.50", review_only=row["requires_review"])["hits"][0]

    hits = search()["matched_cells"]
    assert [(c["atom_id"], c["row"], c["col"]) for c in hits] == [
        (cells[3]["atom_id"], 1, 1),
        (cells[5]["atom_id"], 2, 1),
    ]
    assert hits[0]["region"] == row["cells"][3]["region"]
    row["cells"][3]["row"] = 0
    with pytest.raises(ValueError):
        search()
    del row["cells"]
    assert search()["matched_cells"] == []
