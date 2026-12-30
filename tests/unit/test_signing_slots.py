"""Countersignature slots remain distinct and reviewable on one OCR line."""

from copy import deepcopy

import pytest
from tests.unit.test_contract_names import fields

from omniocr.repair.date_band import regional_date
from omniocr.repair.mobile_band import date_options
from omniocr.review.signing import attach_signing_spans


@pytest.mark.parametrize(
    "label", ["甲方", "乙方", "供方", "卖方", "需方", "采购方", "供应方", "丙 方", "丁方的"]
)
def test_party_is_not_a_document_date(label):
    item = fields(label + "签 署 日 期：2028年12月17日")["sign_date"]
    assert item["normalized"] == "2028-12-17"
    assert "DATE_SIGNATORY_ONLY" in item["reasons"]
    assert item["disposition"] == "needs_review"


@pytest.mark.parametrize(
    "other", ["原协议", "原合同甲方", "拟", "预计采购合同", "上期协议", "旧合同", "参考合同", "最晚"]
)
def test_historical_or_planned_slot_on_either_side(other):
    visible = "本合同签约日期：2028年6月22日"
    irrelevant = other + "签署时间：2012年12月8日"
    for line in (visible + " " + irrelevant, irrelevant + " " + visible):
        item = fields(line)["sign_date"]
        assert item["normalized"] == "2028-06-22"
        assert not item["alternatives"]
        assert [o["normalized"] for o in date_options([line])] == ["2028-06-22"]


@pytest.mark.parametrize("separator", [" ", "；", "　", "", "  "])
def test_two_dates_share_one_atom_but_different_literal_spans(separator):
    line = "甲方签署时间：2027年5月1日" + separator + "乙方签订日期：2027年5月3日"
    item = fields(line)["sign_date"]
    assert item["normalized"] == "2027-05-01" and "FIELD_CONFLICT" in item["reasons"]
    (alt,) = item["alternatives"]
    assert alt["value"] == "2027-05-03"
    assert alt["atom_id"] == item["evidence"][0]["atom_id"]
    assert line[slice(*alt["citation"]["text_span"])] == alt["raw"] == "2027年5月3日"
    assert regional_date([line]) == {"status": "multiple"}
    assert [(o["line"], o["label"]) for o in date_options([line])] == [
        (1, "甲方签署时间"),
        (1, "乙方签订日期"),
    ]


def test_prioritize_document_over_more_frequent_party_day():
    item = fields("甲方签署时间：2029/03/10", "乙方签署日期：2029/03/10", "本合同签订日期：2029/03/12")[
        "sign_date"
    ]
    assert item["normalized"] == "2029-03-12"
    assert item["reasons"] == ["FIELD_CONFLICT"]
    assert len(item["alternatives"]) == 2


def test_month_and_day_are_not_independent_confirmation():
    item = fields("签署时间：2027年4月；签订日期：2027年4月29日")["sign_date"]
    assert item["normalized"] == "2027-04-29" and item["alternatives"][0]["value"] == "2027-04"
    assert item["disposition"] == "needs_review" and "FIELD_CONFLICT" in item["reasons"]


def test_no_silent_loss_of_the_eleventh_conflict():
    item = fields(" ".join(f"签约日期：2031年6月{i}日" for i in range(1, 13)))["sign_date"]
    assert "ALTERNATIVES_TRUNCATED" in item["reasons"]
    assert len(item["alternatives"]) == 10


def test_original_day_and_matching_countersign_do_not_replace_each_other():
    item = fields("甲方签署时间：2028年4月17日", "合同签约日期：2028-04-17")["sign_date"]
    assert item["raw"] == "2028-04-17" and item["alternatives"][0]["raw"] == "2028年4月17日"


@pytest.mark.parametrize(
    "fragment",
    ["2024年5月3日至5月6日", "2026-03-12（预计）", "2025-02-29", "2026年8月12日 交付日期：2026年8月19日"],
)
def test_no_date_inferred_from_ambiguous_tail(fragment):
    line = "甲方签约时间：" + fragment + " 乙方签订日期：2027年5月3日"
    assert [r["normalized"] for r in date_options([line])] == ["2027-05-03"]
    item = fields(line)["sign_date"]
    assert item["normalized"] == "2027-05-03"
    assert item["alternatives"][0]["value"] is None


@pytest.mark.parametrize(
    "case",
    ["visible", "different page", "different atom", "redacted", "stale", "outside", "wrong literal", "word"],
)
def test_review_highlight_only_on_observed_literal(case):
    text = "📑 签约日期：2028年4月16日  乙方签署时间：2028年4月15日"
    f = fields(text)["sign_date"]
    ref = f["evidence"][0]
    hit = {"page_index": 0, "atom_id": ref["atom_id"], "kind": "line", "text": text}
    atom = {**hit, "text_span": [0, len(text)]}
    bundle = {"document": {"pages": [{"page_index": 0, "atoms": [atom]}]}, "fields": [f]}
    if case == "different page":
        hit["page_index"] = 1
    if case == "different atom":
        hit["atom_id"] = "other"
    if case == "redacted":
        f["reasons"].append("REDACTED_BY_ACL")
    if case == "stale":
        hit["text"] = text[::-1]
    if case == "outside":
        atom["text_span"] = [-1, len(text) - 1]
    if case == "wrong literal":
        f["raw"] = "new"
        f["alternatives"][0]["raw"] = "old"
    if case == "word":
        hit["kind"] = "word"
    original = deepcopy(bundle)
    attach_signing_spans(bundle, [hit])
    assert bundle == original
    if case == "visible":
        assert [text[a:b] for a, b in hit["signing_spans"]] == ["2028年4月16日", "2028年4月15日"]
    else:
        assert "signing_spans" not in hit
