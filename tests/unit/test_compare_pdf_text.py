import json
from pathlib import Path

import pytest
from tools.compare_pdf_text import Comparison, load, ratio, render

from omniocr.data_factory.synth import generate


def test_windows_and_numbers_are_distinct_and_page_local():
    x = Comparison(
        Path("a.pdf"), 1, "甲方约定金额" * 8 + "１２.３０ +25% 3 3", "甲方约定金额" * 8 + "12.30 +25% 3"
    )
    assert x.counts["layer_numbers"] == 4 and x.counts["ocr_numbers"] == 3
    assert x.counts["shared_numbers"] == 2 and x.counts["number_differences"] == 1
    assert x.counts["shared"] == x.counts["observed"] == 53
    assert ratio(x.counts) == "99.1%"
    # Repeated text can match only up to the number of copies on the same page.
    repeat = Comparison(Path("a.pdf"), 2, "字" * 31, "字" * 50)
    assert repeat.counts["shared"] == 29
    assert Comparison(Path("a.pdf"), 3, "a" * 29, "a" * 29).counts == {"excluded": 1}
    assert ratio(Comparison(Path("a.pdf"), 4, "a" * 30, "").counts) == "0.0%"


def test_report_escapes_document_text_and_keeps_paths_opt_in(tmp_path):
    row = Comparison(tmp_path / "<a>.pdf", 1, "<script>alert(0)</script>", "</pre><img src=u>")
    body = render([row], "E04")
    assert "<script>" not in body and "<img" not in body and "file://" not in body
    assert "&lt;script&gt;" in body and "&lt;a&gt;" in body
    assert row.source.as_uri() + "#page=1" in render([row], "E04", True)


def test_match_only_same_source_full_success_and_one_engine(tmp_path):
    sample = generate(138)
    source = tmp_path / "a.pdf"
    source.write_bytes(sample.pdf)
    result = tmp_path / "result.json"
    c = dict(
        engine_id="E04",
        candidate_id="a",
        attempt_id="test",
        engine_version=None,
        page_index=0,
        text="合同",
        granularity="line",
        polygon=None,
        localization="unavailable",
    )
    page = dict(
        page_index=0,
        width_px=500,
        height_px=500,
        render_dpi=200,
        render_artifact_id="p",
        render_sha256=None,
        outcome="ok",
        atoms=[
            dict(
                atom_id="block",
                parent_id=None,
                page_index=0,
                kind="block",
                reading_order=0,
                granularity="block",
            ),
            dict(
                atom_id="line",
                parent_id="block",
                page_index=0,
                kind="line",
                reading_order=1,
                granularity="line",
                text="合同",
                text_span=[0, 2],
                candidate_ids=["a"],
            ),
        ],
    )
    doc = dict(
        document_id="d",
        revision=1,
        source_sha256=sample.sha256,
        text_stream_id="s",
        text="合同",
        candidates=[
            c,
            dict(c, candidate_id="b", granularity="word"),
            dict(c, candidate_id="unused", text="替代候选"),
        ],
        pages=[page],
    )

    def read(seen, **changes):
        result.write_text(json.dumps(dict(status="succeeded", document={**doc, **changes})))
        return load(source, result, "E04", seen)

    seen = set()
    rows = read(seen)
    assert len(rows) == 1 and rows[0].ocr == "合同" and len(rows[0].layer) > 30
    with pytest.raises(ValueError, match="duplicated"):
        read(seen)
    for changes in (
        dict(source_sha256="0" * 64),
        dict(candidates=[c, c]),
        dict(candidates=[dict(c, text="误读")]),
        dict(pages=[]),
        dict(candidates=[c, dict(c, candidate_id="z", engine_id="PDF_TEXT")]),
        dict(candidates=[dict(c, granularity="block")]),
    ):
        with pytest.raises(ValueError):
            read(set(), **changes)


def test_surplus_numbers_highlight_all_possible_positions_without_inventing_a_pair():
    lead = "测试正文" * 10
    row = Comparison(Path("a.pdf"), 1, lead + " 22 <a> 22 -30.25 34％", lead + " 22 -30.25 34%")
    output = render([row], "E04")
    assert output.count("<mark>22</mark>") == 2
    assert "<mark>-30.25</mark>" not in output
    assert "<mark>34％</mark>" in output and "<mark>34%</mark>" in output
    assert "<a>" not in output and "&lt;a&gt;" in output
