"""Do not turn a comparison of uncertain OCR into a third vote or a draft."""

from copy import deepcopy

import pytest
from tests.unit.test_amount_pair import IDS, sample

from omniocr.extraction.synthetic import box
from omniocr.repair.mobile_band import price_reading
from omniocr.review.amount_pair import amount_pair, band_agrees
from omniocr.review.gross_readings import compare_gross
from omniocr.review.gross_selection import corroborated


def setup_rows(layout="open", suffix="整", fraction="", mark="关"):
    first = "本合同价格为人民币（大写）陆万贰仟元" + suffix + "（￥62"
    tail = "000" + fraction + "）"
    b = sample(first, tail + "（含税）")
    doc = b["document"]
    hits = deepcopy(doc["pages"][0]["atoms"])
    doc["candidates"][0]["text"] = first.replace("贰仟", "贰什").replace("叁", "参").replace("￥", mark)
    lines = [first, tail + "（含税"]
    boxes = [h["polygon"] for h in hits]
    if layout in ("before", "after"):
        lines = [first, tail, "（含税）"]
        boxes[1:] = [box(16, 62, 310, 80), box(304, 63, 626, 81)]
        if layout == "before":
            lines[1:] = lines[:0:-1]
            boxes[1:] = boxes[:0:-1]
    if layout == "closed":
        lines[-1] += "）"
    region = dict(
        engine="E10",
        page_index=0,
        atom_id="a",
        roi=[0, 0, 660, 114],
        candidate_ids=["crop" + str(i) for i in range(len(lines))],
    )
    b["repair"] = {"price_bands": [region]}
    return b, (doc, hits, region, lines, boxes)


@pytest.mark.parametrize("layout", ["open", "before", "after", "closed"])
@pytest.mark.parametrize("mark", ["半", "关", "羊", "Y"])
@pytest.mark.parametrize("suffix,fraction", [("整", ""), ("叁角伍分", ".35")])
def test_keep_observed_mark_and_words(layout, mark, suffix, fraction):
    b, args = setup_rows(layout, suffix, fraction, mark)
    _, _, _, lines, boxes = args
    out, pin = compare_gross(*args)
    assert pin and out["crop_line"] == (3 if layout == "before" else 2)
    assert out["status"] == ("same_digits" if layout == "closed" else "boundary")
    first, page, crop = out["readings"]
    assert first["symbol"] == mark and first["marker_unclear"] and first["words_unreadable"]
    assert first["words"] == "陆万贰什元" + suffix.replace("叁", "参")
    assert first["digits"] == page["digits"] == crop["digits"] == "62\n000" + fraction
    assert crop.get("tax_boundary") == {"open": "open", "closed": None}.get(layout, "detached")
    assert crop["regional"] and not page.get("regional")
    band = price_reading(lines, boxes)
    assert not corroborated(out, band, lines)
    assert not amount_pair(b, IDS, pin)
    assert not any("normalized" in row or "value" in row for row in out["readings"])


@pytest.mark.parametrize("change", ["different", "label", "changed_suffix", "deletion"])
def test_disagreements_and_raw_label_remain_bound(change):
    _, args = setup_rows("before")
    raw = args[0]["candidates"]
    _, pin = compare_gross(*args)
    if change == "different":
        raw[0]["text"] = raw[0]["text"].replace("62", "63")
    elif change == "label":
        raw[0]["text"] = raw[0]["text"].replace("大写", "大与")
    elif change == "deletion":
        raw[0]["text"] = raw[0]["text"][:-2]
    else:
        raw[2]["text"] = raw[2]["text"].replace("000", "009")
    out, changed = compare_gross(*args)
    assert pin != changed
    assert out["status"] == {"label": "boundary", "deletion": "incomplete"}.get(change, "different")
    if change == "label":
        assert out["readings"][0]["damaged_label"] == "大与"
    if change == "deletion":
        assert out["readings"][0]["digits"] == "\n000"


@pytest.mark.parametrize(
    "problem",
    [
        "foreign",
        "terms",
        "change_role",
        "tax",
        "head_gap",
        "tail_gap",
        "other_clause",
        "no_page_peer",
        "out_of_roi",
        "rotated",
        "moved",
        "not_observed",
        "attempt",
        "shared_raw",
        "shared_crop",
        "over_limit",
        "additional",
        "reused",
        "wrong_source",
        "different_page",
        "bad_shape",
        "duplicate_id",
    ],
)
def test_unrelated_or_incomplete_origins(problem):
    _, args = setup_rows("after")
    doc, hits, region, lines, boxes = args
    first, second, tail, other = doc["candidates"]
    if problem == "foreign":
        first["text"] = first["text"].replace("关", "$")
    if problem == "terms":
        first["text"] = first["text"].replace("陆万", "预付陆万")
    if problem == "change_role":
        first["text"] = first["text"].replace("价格", "价款")
    if problem == "tax":
        lines[2] = "（未税）"
    if problem == "head_gap":
        first["text"] = first["text"].replace("62", "6 2")
    if problem == "tail_gap":
        tail["text"] = tail["text"].replace("000", "00 0")
    if problem == "other_clause":
        lines[0] = "1.2 " + lines[0]
    if problem == "no_page_peer":
        doc["candidates"].remove(other)
    if problem == "out_of_roi":
        region["roi"][2] = 623
    if problem == "rotated":
        boxes.reverse()
    if problem == "moved":
        boxes[2] = box(389, 62, 570, 80)
    if problem == "not_observed":
        hits.pop()
    if problem == "attempt":
        second["attempt_id"] = other["attempt_id"] = first["attempt_id"]
    if problem == "shared_raw":
        second["raw_artifact_id"] = other["raw_artifact_id"] = first["raw_artifact_id"]
    if problem == "shared_crop":
        region["candidate_ids"][0] = tail["candidate_id"]
    if problem == "over_limit":
        lines[0] = " " * 512 + lines[0]
    if problem == "additional":
        lines[2] += "另行支付"
    if problem == "reused":
        doc["pages"][0]["atoms"][0]["candidate_ids"].append(tail["candidate_id"])
    if problem == "wrong_source":
        first["repair_accepted"] = True
    if problem == "different_page":
        first["page_index"] = 2
    if problem == "bad_shape":
        boxes[2][0] = (float("nan"), 63)
    if problem == "duplicate_id":
        doc["candidates"].append(deepcopy(tail))
    assert not compare_gross(*args)


@pytest.mark.parametrize("flag", ["tax_boundary", "damaged_label"])
def test_reject_untrusted_flags_even_with_clean_readings(flag):
    b, args = setup_rows("closed")
    doc, _, _, lines, boxes = args
    doc["candidates"][0]["text"] = lines[0]
    matrix, pin = compare_gross(*args)
    proof = amount_pair(b, IDS, pin)
    band = {**price_reading(lines, boxes), "engine": "E10", "comparison_rows": matrix}
    assert proof and band_agrees(band, proof)
    matrix["readings"][-1][flag] = "uncertain"
    assert not band_agrees(band, proof)


@pytest.mark.parametrize("bracket", ["〈(", "（(", "(（", "〈〈"])
def test_duplicate_bracket_is_retained_as_damage(bracket):
    _, args = setup_rows("open")
    first = args[0]["candidates"][0]
    first["text"] = first["text"].replace("（关", bracket + "半")
    matrix, _ = compare_gross(*args)
    obs = matrix["readings"][0]
    assert obs["symbol"] == "半" and obs["marker_unclear"]
    assert obs["extra_bracket"] == bracket
    assert matrix["status"] == "boundary"


@pytest.mark.parametrize("problem", ["duplicate", "three", "missing", "other_label", "foreign", "noise"])
def test_double_bracket_is_not_a_mark(problem):
    _, args = setup_rows("open")
    first = args[0]["candidates"][0]
    first["text"] = first["text"].replace(
        "（关",
        {
            "duplicate": "〈(半半",
            "three": "〈((半",
            "missing": "〈(",
            "other_label": "〈(未税",
            "foreign": "〈(£",
            "noise": "〈(XX",
        }[problem],
    )
    assert not compare_gross(*args)
