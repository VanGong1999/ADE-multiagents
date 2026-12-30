"""Cross-engine figures must be independently located and actually observed."""

import pytest

from omniocr.review.clues import compare_price_line


@pytest.mark.parametrize(
    "variant",
    [
        "same",
        "different",
        "inline",
        "cropped",
        "far",
        "column",
        "other_parent",
        "wrong_engine",
        "other_role",
        "different_text",
        "unseen",
        "net_only",
        "other_page",
        "garbled",
        "qualified",
        "wrong_scale",
        "negative",
    ],
)
def test_cross_read_requires_same_observed_printed_role(variant):
    title = "4.12 本合同价格为人民币（大写）伍万元整"
    ending = "（￥50,000.00元）（含税），其中，不含税价为人民币47,000.00元"
    first = dict(
        atom_id="a",
        kind="line",
        parent_id="block",
        localization="native",
        text=title,
        page_index=0,
        reading_order=0,
        polygon=[[20, 10], [320, 10], [320, 36], [20, 36]],
        candidate_ids=["c1"],
    )
    second = {
        **first,
        "atom_id": "b",
        "text": ending,
        "reading_order": 1,
        "polygon": [[20, 42], [320, 42], [320, 68], [20, 68]],
        "candidate_ids": ["c2"],
    }
    region = dict(page_index=0, roi=[0, 0, 400, 100], atom_id="a")
    if variant == "cropped":
        region["roi"][-1] = 64
    if variant == "far":
        first["polygon"] = [[10, 3], [320, 3], [320, 10], [10, 10]]
    if variant == "column":
        second["polygon"] = [[321, 42], [399, 42], [399, 68], [321, 68]]
    if variant == "other_parent":
        second["parent_id"] = "other"
    if variant == "different":
        second["text"] = ending.replace("50,000", "50,007")
    if variant == "net_only":
        second["text"] = ending.replace("（含税）", "（不含税）")
    if variant == "garbled":
        second["text"] = ending.replace("50,000", "5O,000")
    if variant == "qualified":
        first["text"] = "预付" + title
    if variant == "wrong_scale":
        second["text"] = ending.replace("元）", "万元）")
    if variant == "negative":
        second["text"] = ending.replace("￥", "￥-")
    if variant == "inline":
        first["text"] += ending
    atoms = [first] if variant == "inline" else [first, second]
    candidates = [
        dict(
            candidate_id=atom["candidate_ids"][0],
            page_index=0,
            engine_id="E09",
            granularity="line",
            text=atom["text"],
        )
        for atom in atoms
    ]
    if variant == "wrong_engine":
        candidates[-1]["engine_id"] = "E02"
    if variant == "other_page":
        candidates[-1]["page_index"] = 1
    if variant == "different_text":
        candidates[-1]["text"] = "0"
    doc = {"pages": [{"page_index": 0, "atoms": atoms}], "candidates": candidates}
    read = compare_price_line(
        doc,
        atoms[:1] if variant == "unseen" else atoms,
        region,
        "50000.00",
        ["技术服务费总额" if variant == "other_role" else title, ending],
    )
    if variant in {"same", "inline", "different"}:
        assert read and read["status"] == ("mismatch" if variant == "different" else "match")
        assert read["atom_id"] == atoms[-1]["atom_id"]
    else:
        assert read is None
