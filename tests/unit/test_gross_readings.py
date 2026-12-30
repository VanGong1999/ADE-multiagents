"""Contract price clauses discovered in development, with independent fictitious values."""

from copy import deepcopy
from types import SimpleNamespace

import pytest
from tests.unit.test_amount_pair import IDS, sample
from tests.unit.test_contract_names import fields

from omniocr.extraction.grouped_price import split_comparison
from omniocr.repair.mobile_band import numeric_lines, price_reading
from omniocr.review import handoff
from omniocr.review.amount_pair import amount_pair
from omniocr.review.gross_readings import compare_gross, gross_sample

HEADER = "2.3 本合同价格为：人民币（大写）壹拾贰万叁仟肆佰伍拾陆元整"
AMOUNT = "（￥123,456.00）（含税）"
NET = "，其中，不含税价格人民币___壹拾万"
LEFT = HEADER + "（￥12"
RIGHT = "3,456.00）（含税）"
ROI = dict(engine="E10", page_index=0, atom_id="a", roi=[0, 0, 660, 114])


@pytest.mark.parametrize("inline", [True, False])
@pytest.mark.parametrize("blank", ["_", "＿"])
def test_separate_ruled_tax_line(inline, blank):
    head = HEADER.replace("壹拾", blank + "壹拾")
    tail = AMOUNT + NET.replace("_", blank)
    f = fields(*([head + tail] if inline else [head, tail]))["amount"]
    assert f["raw"] == "￥123,456.00" and f["normalized"] == "123456.00"
    assert f["disposition"] == "needs_review" and "CNY_NET_CONTINUATION" in f["reasons"]
    assert f["cny_check"]["status"] == "match" and f["cny_check"]["raw"] in head
    assert f["evidence"][0]["atom_id"].startswith("p0-l0" if inline else "p0-l1")


@pytest.mark.parametrize("end", ["", "折扣", "单价", "3.5", "_" * 10 + "壹万", "预付壹万"])
def test_incomplete_or_qualified(end):
    assert fields(HEADER, AMOUNT + NET[:-3] + end)["amount"]["normalized"] is None


def test_before_group_break():
    doc = sample(LEFT, RIGHT)
    check = amount_pair(doc, IDS, None)
    assert check and check.view["value"] == "123456.00"
    assert check.view["head"] == "￥12" and check.view["tail"] == "3,456.00"
    assert check.view["engines"] == ["E09", "E10"]
    lines = [LEFT, RIGHT]
    result = price_reading(lines)
    assert result and result["digits"] == "12\n3,456.00" and result["status"] == "match"
    assert numeric_lines(lines, result["digits"]) == [1, 2]
    assert not numeric_lines(lines * 2, result["digits"])
    assert not numeric_lines(lines, "12\n33,456.00")
    assert not amount_pair(sample(LEFT, RIGHT + "，本合同价格包括服务费"), IDS, None)
    assert split_comparison(LEFT, RIGHT + "，本合同价格包括服务费")["status"] == "match"
    boxes = [[[x, y], [x + 100, y], [x + 100, y + 16], [x, y + 16]] for x, y in [(20, 10), (180, 30)]]
    assert price_reading(lines, boxes)["status"] == "region_only"
    assert price_reading(["保证金", *lines])["status"] == "region_only"


@pytest.mark.parametrize("right", ["33,456.00", "3,45.00", "3.456.00", "3456.00", "3 ,456.00", "3,45 6.00"])
def test_unknown_boundary(right):
    assert not split_comparison(LEFT, RIGHT.replace("3,456.00", right))


def comparison():
    lines = [HEADER.replace("叁", "参"), AMOUNT.replace(",", ".") + NET]
    bundle = sample(*lines)
    doc = bundle["document"]
    doc["candidates"][0]["text"] = HEADER.replace("拾", "拾 ", 1)
    doc["candidates"][2]["text"] = AMOUNT.replace("￥", "Y_").replace("）（", "_）〈") + NET
    atoms = deepcopy(doc["pages"][0]["atoms"])
    return doc, atoms, deepcopy(ROI), lines, [a["polygon"] for a in atoms]


def test_preserve_independent_readings():
    args = comparison()
    out, pin = compare_gross(*args)
    assert out["status"] == "punctuation" and out["atom_id"] == "b" and out["crop_line"] == 2
    first, page, local = out["readings"]
    assert first["symbol"] == "Y" and first["digits"] == "123,456.00" and first["marker_unclear"]
    assert "拾 " in first["words"] and not first["words_unreadable"]
    assert page["digits"] == "123.456.00" and page["ambiguous"] and page["words_unreadable"]
    assert local == dict(page, regional=True)
    assert "raw_artifact_id" not in str(out)
    second = args[0]["candidates"][2]
    second["text"] = AMOUNT.replace("456", "458")
    new, new_pin = compare_gross(*args)
    assert new_pin != pin and new["status"] == "different" and new["readings"][0]["words_conflict"]
    second["text"] = AMOUNT.replace("￥", "")
    row = compare_gross(*args)[0]["readings"][0]
    assert row["symbol"] == "" and row["marker_unclear"]


@pytest.mark.parametrize(
    "failure",
    [
        "outside",
        "hidden",
        "changed",
        "rotated",
        "parent",
        "attempt",
        "reused",
        "dup",
        "page",
        "order",
        "column",
        "repair",
        "scope",
        "extra",
    ],
)
def test_no_guessing_across_boundaries(failure):
    doc, hits, region, lines, boxes = comparison()
    atoms = doc["pages"][0]["atoms"]
    alt = doc["candidates"][2]
    if failure == "outside":
        region["roi"][2] = 619
    if failure == "hidden":
        hits.pop()
    if failure == "changed":
        hits[1]["text"] = "other"
    if failure == "rotated":
        boxes.reverse()
    if failure == "parent":
        atoms[1]["parent_id"] = "another"
    if failure == "attempt":
        alt["attempt_id"] = "another"
    if failure == "reused":
        atoms[0]["candidate_ids"].append(alt["candidate_id"])
    if failure == "dup":
        doc["candidates"].append(alt)
    if failure == "page":
        alt["page_index"] = 3
    if failure == "order":
        atoms[1]["reading_order"] = 0
    if failure == "column":
        alt["polygon"] = [[70, 88], [620, 88], [620, 109], [70, 109]]
    if failure == "repair":
        alt["repair_accepted"] = False
    if failure == "scope":
        lines[0] = lines[0].replace("2.3", "2.5")
    if failure == "extra":
        lines.append(HEADER)
        boxes.append(boxes[0])
    assert not compare_gross(doc, hits, region, lines, boxes)


def test_raw_line_and_role():
    assert gross_sample([LEFT, RIGHT]).digits == "12\n3,456.00"
    assert gross_sample([HEADER[:-4], HEADER[-4:] + AMOUNT]).words.endswith("\n" + HEADER[-4:])
    for s in [
        HEADER + AMOUNT.replace("456", "45 6"),
        HEADER + AMOUNT + "，其中不含税价暂定",
        HEADER.replace("叁", "预付") + AMOUNT,
    ]:
        assert not gross_sample([s])


def test_recheck_uses_observed_inputs(monkeypatch):
    doc, hits, region, lines, boxes = comparison()
    bundle = dict(document=doc, page_artifacts={"0": "page"}, repair=dict(price_bands=[region]))
    monkeypatch.setattr(handoff, "_hidden", lambda scope: scope == "masked")

    def verified(*args, polygons):
        polygons.extend(boxes)
        return {"status": "region_only"}, lines, False

    monkeypatch.setattr(handoff, "_verified_band", verified)
    item = SimpleNamespace(target="field:amount", atom_id=None, document_id="doc", revision=3)
    for h in hits:
        h["handle"] = handoff.handle("doc", 3, h["atom_id"])
    assert handoff._price_bands(None, "masked", item, bundle, hits) is None
    digest = handoff._price_bands(None, "review", item, bundle, hits)
    assert digest and "comparison_rows" in hits[0]["price_band"]
    receipt = SimpleNamespace(coverage=dict(price_band_digest=digest), handles=[h["handle"] for h in hits])
    replay = handoff._verify_bands(None, "review", item, bundle, receipt)
    assert replay[0]["price_band"] == hits[0]["price_band"]
    doc["candidates"][0]["raw_artifact_id"] = "replaced"
    with pytest.raises(handoff.ReviewError, match="reload"):
        handoff._verify_bands(None, "review", item, bundle, receipt)


def test_group_before_separately_written_net():
    gross = RIGHT.replace("00）", "00元）") + NET
    following = "零陆佰元整（小写）（￥100,600.00元），税率为百分之六。"
    lines = [HEADER + "（￥1", "2" + gross, following]
    assert price_reading(lines) == {
        "role": "gross",
        "words": "壹拾贰万叁仟肆佰伍拾陆元整",
        "computed": "123456.00",
        "status": "match",
        "digit_layout": "wrapped",
        "digits": "1\n23,456.00",
    }
    assert "tax_status" not in price_reading(lines)


@pytest.mark.parametrize("change", ["尾款", "美元", "另付", "", "第一期", "¥", "违约金"])
def test_unrelated_following_value(change):
    lines = [LEFT, RIGHT + change, "零陆佰元整（小写）（￥100,600.00元）"]
    result = price_reading(lines)
    assert not result or result["status"] == "region_only"


@pytest.mark.parametrize("suffix", ["壹拾叁萬", "壹拾万七", "贰万陸"])
def test_truncated_net_numeral_excluded_from_evidence(suffix):
    f = fields(HEADER, AMOUNT + "，其中，不含税价格人民币" + suffix)["amount"]
    assert f["normalized"] == "123456.00" and f["raw"] == "￥123,456.00"
    assert f["disposition"] == "needs_review" and "CNY_NET_CONTINUATION" in f["reasons"]
    assert suffix not in f["cny_check"]["raw"]


@pytest.mark.parametrize(
    "suffix", ["贰万另", "壹拾元/月", "贰万整起", "玖万暂定", "贰万港币", "贰万①", "贰万一百"]
)
def test_unrecognized_net_tail_not_stripped(suffix):
    assert fields(HEADER, AMOUNT + "，其中，不含税价格人民币" + suffix)["amount"]["normalized"] is None


def test_mobile_self_agreement_does_not_silence_tesseract(monkeypatch):
    from omniocr.review.amount_pair import band_agrees

    doc, hits, region, _, boxes = comparison()
    lines = [HEADER, AMOUNT + NET]
    doc["candidates"][2]["text"] = AMOUNT.replace("456", "459")
    bundle = dict(document=doc, page_artifacts={"0": "page"}, repair=dict(price_bands=[region]))
    monkeypatch.setattr(handoff, "_hidden", lambda scope: False)

    def verified(*args, polygons):
        polygons.extend(boxes)
        return price_reading(lines), lines, False

    monkeypatch.setattr(handoff, "_verified_band", verified)
    item = SimpleNamespace(target="field:amount", atom_id=None)
    for h in hits:
        h["handle"] = h["atom_id"]
    hits[1]["price_hint"] = {"label_atom": "a"}
    assert handoff._price_bands(None, None, item, bundle, hits)
    band = hits[0]["price_band"]
    assert band["status"] == "match" and band["comparison_rows"]["status"] == "different"
    assert "price_hint" not in hits[1]
    assert not band_agrees(band, None)
