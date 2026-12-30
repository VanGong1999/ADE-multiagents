"""An unrecognizable section number may explain a discrepancy, never prove a match."""

import pytest
from tests.unit.test_gross_readings import AMOUNT, HEADER, NET, comparison

from omniocr.review.gross_readings import compare_gross


@pytest.mark.parametrize("symbol", ["V", "Y", "￥"])
@pytest.mark.parametrize("change", [True, False])
def test_disclose_uncertain_section_without_assigning_it(symbol, change):
    doc, hits, region, _, boxes = comparison()
    first, second = doc["candidates"][::2]
    first["text"] = HEADER.replace("2.3", "2.?").replace("壹拾", "壹 拾")
    second["text"] = AMOUNT.replace("￥", symbol).replace("456", "457" if change else "456") + NET
    out, _ = compare_gross(doc, hits, region, [HEADER, AMOUNT + NET], boxes)
    assert out["status"] == ("different" if change else "punctuation")
    peer = out["readings"][0]
    assert peer["section_unclear"] and peer["symbol"] == symbol and peer["marker_unclear"] == (symbol != "￥")
    assert peer["words"].startswith("壹 拾")
    assert "value" not in peer and "normalized" not in peer


@pytest.mark.parametrize(
    "mode",
    [
        "major",
        "known",
        "different_role",
        "foreign",
        "partial",
        "missing_peer",
        "currency_code",
        "gap",
        "conflict",
    ],
)
def test_no_cross_section_or_synthetic_evidence(mode):
    doc, hits, region, _, boxes = comparison()
    first, second = doc["candidates"][::2]
    first["text"] = HEADER.replace("2.3", {"major": "4.?", "known": "2.6"}.get(mode, "2.?"))
    if mode == "different_role":
        first["text"] = first["text"].replace("合同价格", "合同总价")
    if mode == "conflict":
        first["text"] = first["text"].replace("壹拾", "预付")
    if mode == "missing_peer":
        doc["candidates"].pop()
    second["text"] = AMOUNT.replace("￥", {"foreign": "$", "currency_code": "USD"}.get(mode, "V")) + NET
    if mode == "partial":
        second["text"] = second["text"].replace("含税", "未税")
    if mode == "gap":
        second["text"] = second["text"].replace("456", "4 56")
    assert compare_gross(doc, hits, region, [HEADER, AMOUNT + NET], boxes) is None
