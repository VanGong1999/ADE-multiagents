"""Review-only prices with a line break inside an integer or a damaged separator."""

from copy import deepcopy

import pytest
from tests.unit.test_amount_pair import IDS, sample
from tests.unit.test_contract_names import fields

from omniocr.extraction.grouped_price import wrapped_rows
from omniocr.repair.mobile_band import numeric_lines, price_reading
from omniocr.review.amount_pair import amount_pair
from omniocr.review.clues import attach_price_hints, page_clues
from omniocr.review.gross_readings import compare_gross, gross_sample
from omniocr.review.gross_selection import corroborated

TITLE = "3.8.2本合同价格为人民币（大写）贰拾叁万肆仟伍佰陆拾柒元整（￥"
END = "）（含税），本合同价格包括安装费、运输费。"
REGION = dict(engine="E10", page_index=0, atom_id="a", roi=[0, 0, 640, 110])


def rows(first="23", last="4567"):
    lines = [TITLE + first, last + END]
    bundle = sample(*lines)
    hits = deepcopy(bundle["document"]["pages"][0]["atoms"])
    return bundle, hits, lines, [h["polygon"] for h in hits]


@pytest.mark.parametrize("split", [1, 2, 3, 4])
@pytest.mark.parametrize("digits", ["234567", "234557"])
def test_integer_checked_without_proposing_fragments(split, digits):
    bundle, hits, lines, boxes = rows(digits[:split], digits[split:])
    assert price_reading(lines)["status"] == "region_only"
    band = price_reading(lines, boxes)
    assert band["status"] == ("match" if digits == "234567" else "mismatch")
    assert band["digits"] == digits[:split] + "\n" + digits[split:]
    assert numeric_lines(lines, band["digits"]) == [1, 2]
    assert numeric_lines(lines * 2, band["digits"]) == []
    assert not gross_sample(lines)
    assert page_clues(bundle, "amount")[0]["split_check"]
    attach_price_hints(bundle, hits)
    check = hits[0]["split_check"]
    assert check["next_atom"] == "b" and check["computed"] == "234567.00"
    assert check["head"] == "￥" + digits[:split] and check["tail"] == digits[split:]
    assert not amount_pair(bundle, IDS, None)
    assert fields(*lines)["amount"]["normalized"] is None


@pytest.mark.parametrize(
    "bad",
    ["美元", "本合同单价", "另计", "税额", "分期", "预付", "尾款另付", "违约金", "￥23456", "暂定", "不含税"],
)
def test_no_extra_qualifier(bad):
    assert not wrapped_rows(TITLE + "2", "34567" + END + bad)


@pytest.mark.parametrize(
    "first,last",
    [
        ("0", "234567"),
        ("3", "45"),
        ("2", "34 567"),
        ("2.", "34567"),
        ("23", "45.67"),
        ("234", "5.678.00"),
        ("23456", "7"),
        ("2345", "678901234"),
    ],
)
def test_boundary(first, last):
    assert not wrapped_rows(TITLE + first, last + END)


@pytest.mark.parametrize(
    "change", ["different-block", "gap", "overlap", "partial", "changed", "order", "missing", "page"]
)
def test_require_two_visible_rows(change):
    bundle, hits, lines, boxes = rows()
    b = bundle["document"]["pages"][0]["atoms"][1]
    if change == "different-block":
        b["parent_id"] = "other"
    if change == "gap":
        b["polygon"] = [[x, y + 300] for x, y in b["polygon"]]
    if change == "overlap":
        b["polygon"] = boxes[0]
    if change == "partial":
        hits.pop()
    if change == "changed":
        hits[0]["text"] += "4"
    if change == "order":
        b["reading_order"] = 0
    if change == "missing":
        b["localization"] = "unavailable"
    if change == "page":
        hits[1]["page_index"] = 2
    attach_price_hints(bundle, hits)
    assert not any("price_hint" in h or "split_check" in h for h in hits)
    assert price_reading(lines, boxes[::-1])["status"] == "region_only"


@pytest.mark.parametrize("sep", [".", "．"])
@pytest.mark.parametrize("capital", ["肆", "肄"])
def test_double_dot_is_never_repaired(sep, capital):
    bundle, hits, lines, boxes = rows("23", "4" + sep + "567.00")
    lines[0] = lines[0].replace("肆", capital)
    result = price_reading(lines, boxes)
    assert result["status"] == ("ambiguous" if capital == "肆" else "unclear_digits")
    assert result["digits"] == "23\n4" + sep + "567.00"
    assert numeric_lines(lines, result["digits"]) == [1, 2]
    assert ("computed" in result) == (capital == "肆")
    attach_price_hints(bundle, hits)
    assert hits[0]["split_check"]["status"] == "ambiguous"
    assert not amount_pair(bundle, IDS, None)


@pytest.mark.parametrize("prefix,expected", [("", "incomplete"), ("23", "same_digits"), ("25", "different")])
def test_partial_tesseract(prefix, expected):
    bundle, hits, lines, boxes = rows()
    doc = bundle["document"]
    doc["candidates"][0]["text"] = TITLE[:-2] + "羊" + prefix
    view, pin = compare_gross(doc, hits, REGION, lines, boxes)
    assert pin and view["status"] == expected
    peer = view["readings"][0]
    assert peer["prefix_missing"] is (not prefix) and peer["marker_unclear"]
    assert peer["digits"] == prefix + "\n4567"
    assert not corroborated(view, price_reading(lines, boxes), lines)
    doc["candidates"][1]["attempt_id"] = "elsewhere"
    assert not compare_gross(doc, hits, REGION, lines, boxes)


@pytest.mark.parametrize("failure", ["moved", "outside", "corrupt", "absent"])
def test_no_cross_engine_claim_when_geometry_fails(failure):
    bundle, hits, lines, boxes = rows("23", "4.567.00")
    doc = bundle["document"]
    doc["candidates"][0]["text"] = TITLE[:-2] + "羊23"
    assert compare_gross(doc, hits, REGION, lines, boxes)[0]["status"] == "punctuation"
    alt = doc["candidates"][2]
    if failure == "moved":
        alt["polygon"] = boxes[0]
    if failure == "outside":
        alt["polygon"] = [[x + 25, y] for x, y in boxes[1]]
    if failure == "corrupt":
        alt["text"] = alt["text"].replace("567", "56 7")
    if failure == "absent":
        hits.pop()
    assert compare_gross(doc, hits, REGION, lines, boxes) is None


def test_missing_prefix_still_warns_on_changed_suffix():
    bundle, hits, lines, boxes = rows("2", "34567")
    doc = bundle["document"]
    doc["candidates"][0]["text"] = TITLE[:-2] + "羊"
    doc["candidates"][2]["text"] = "34587" + END
    view, pin = compare_gross(doc, hits, REGION, lines, boxes)
    assert pin and view["status"] == "different"
    assert view["readings"][0]["prefix_missing"]
