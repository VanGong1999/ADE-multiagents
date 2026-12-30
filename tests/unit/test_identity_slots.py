"""Purchase identifiers must retain scope, original offsets and alternatives."""

import pytest
from tests.unit.extraction_helpers import Table
from tests.unit.test_contract_names import fields
from tests.unit.test_distinct_contract_sources import extract


@pytest.mark.parametrize("role", ["甲方", "乙 方", "供应方", "需方", "采购方的", "丁方"])
@pytest.mark.parametrize("label", ["合同编号", "合 同 编 码", "合同　号　码", "Contract No"])
def test_party_frequency_is_not_scope(role, label):
    party = f"{role}{label}：AZ-950"
    result, _ = extract([[party], [party], ["合同编号：AZ-059"]])
    f = result["contract_no"]
    assert f["normalized"] == "AZ-059"
    assert f["disposition"] == "needs_review" and "FIELD_CONFLICT" in f["reasons"]
    assert len(f["alternatives"]) == 2
    assert all(a["party_only"] and a["raw"] == "AZ-950" for a in f["alternatives"])


@pytest.mark.parametrize(
    "prefix",
    ["原采购", "关联服务", "上期框架", "原始技术", "被替代的销售", "参考采购", "引用的", "前次的甲方"],
)
@pytest.mark.parametrize("reverse", [False, True])
def test_referenced_contract_is_not_the_current_document(prefix, reverse):
    pair = [prefix + "合 同 编 号：OLD-021", "本合同号码：NE-41"]
    if reverse:
        pair.reverse()
    f = fields("；".join(pair))["contract_no"]
    assert f["normalized"] == "NE-41" and not f["alternatives"]


@pytest.mark.parametrize("punctuation", [" ", "　", "；", ";", "，", ","])
@pytest.mark.parametrize("cell", [False, True])
def test_adjacent_aliases_keep_citations(punctuation, cell):
    line = f"甲方合同编号：AH-074{punctuation}乙方合同编码：BH-073"
    item = Table([[line]]) if cell else line
    f = fields(item, "本合同号码：MN-710")["contract_no"]
    assert f["raw"] == "MN-710" and "FIELD_CONFLICT" in f["reasons"]
    assert [a["raw"] for a in f["alternatives"]] == ["AH-074", "BH-073"]
    for a in f["alternatives"]:
        assert a["party_only"] and line[slice(*a["citation"]["text_span"])] == a["raw"]


@pytest.mark.parametrize(
    "slot",
    [
        "合同编号（甲方）：AZ-911",
        "合同编码 (乙方): AZ-911",
        "合同号码：AZ-911（需方）",
        "合 同 编 号（丙方）：AZ-911",
        "采购方合同编码：AZ-911",
    ],
)
def test_only_party_references(slot):
    f = fields(slot)["contract_no"]
    assert f["normalized"] == "AZ-911" and f["disposition"] == "needs_review"
    assert "CONTRACT_NUMBER_PARTY_ONLY" in f["reasons"]


@pytest.mark.parametrize("sep", ["，", ",", "；", ";", "  "])
def test_adjacent_number_date(sep):
    result = fields("合 同 编 号：D-904" + sep + "签 订 日 期：2028年7月14日")
    assert result["contract_no"]["normalized"] == "D-904"
    assert result["sign_date"]["normalized"] == "2028-07-14"


def test_earlier_party_reference_does_not_mask_matching_document():
    f = fields("乙方合同编码：CW-122", "本合同编号：CW-122")["contract_no"]
    assert "FIELD_CONFLICT" not in f["reasons"] and "CONTRACT_NUMBER_PARTY_ONLY" not in f["reasons"]
    assert f["evidence"][0]["atom_id"] == "p0-l1" and f["alternatives"][0]["party_only"]


def test_complete_warned_date_over_party_but_no_auto_confirmation():
    f = fields("甲方签订日期：2029年6月16日", "合同签订日期：2029.06-17")["sign_date"]
    assert f["normalized"] == "2029-06-17"
    assert {"DATE_MIXED_SEPARATORS", "FIELD_CONFLICT"} <= set(f["reasons"])
    assert f["alternatives"][0]["party_only"] and f["disposition"] == "needs_review"


def test_never_complete_a_partial_date_from_party():
    f = fields("本合同签署日期：2028年11月", "采购方签署时间：2028/12/28")["sign_date"]
    assert f["normalized"] == "2028-12-28" and f["alternatives"][0]["value"] == "2028-11"
    assert "DATE_SIGNATORY_ONLY" in f["reasons"]


@pytest.mark.parametrize("bad", ["ZH 019", "ZH-19/新", "ZH-192，旧版", "ZH-192（变更）", "ZH-192-与原件不符"])
def test_do_not_repair_identifiers(bad):
    f = fields("甲 方 合 同 编 号 ：" + bad)["contract_no"]
    assert f["normalized"] is None


@pytest.mark.parametrize(
    "path,slot,raw", [("contract_no", "合同编号", "CN-648"), ("sign_date", "签署日期", "2028年6月12日")]
)
@pytest.mark.parametrize("first_party", [True, False])
def test_distinct_occurrences_of_matching_values(path, slot, raw, first_party):
    entries = ["甲方" + slot + "：" + raw, "本合同" + slot.replace("合同", "") + "：" + raw]
    if not first_party:
        entries.reverse()
    line = "；".join(entries)
    f = fields(line)[path]
    assert "FIELD_CONFLICT" not in f["reasons"]
    assert f["evidence"][0]["text_span"][0] == (line.rindex(raw) if first_party else line.index(raw))
    assert len(f["alternatives"]) == 1 and f["alternatives"][0]["party_only"]
    assert f["alternatives"][0]["citation"]["text_span"][0] != (f["evidence"][0]["text_span"][0])


@pytest.mark.parametrize("part", ["PK-054", "800B"])
@pytest.mark.parametrize("separator", [" ", "　", "   "])
def test_model_cannot_clip_spaced_id(part, separator):
    from tests.unit.extraction_helpers import Builder, page_artifacts
    from tests.unit.test_contract_names import SCHEMA

    from omniocr.extraction.grounding import GroundingContext, ground
    from omniocr.extraction.parse import Proposal

    rev = Builder([["本合同号码：PK-054" + separator + "800B"]]).build()
    ctx = GroundingContext.build(rev, page_artifacts(rev), SCHEMA)
    p = Proposal("model", 0, "contract_no", "contract_no", None, part, ("p0-l0",), None)
    assert not ground(p, SCHEMA.by_path()["contract_no"], ctx).supported


@pytest.mark.parametrize("heading", ["合同编码", "合同号码", "本合同编号"])
@pytest.mark.parametrize(
    "case",
    [
        "spatial",
        "reversed",
        "different_digits",
        "different_heading",
        "another_latin",
        "short",
        "offset",
        "native",
        "historical",
        "unlocated",
        "party",
        "shared",
    ],
)
def test_whole_line_prefix_disagreement_retains_both_sources(heading, case):
    from tests.unit.extraction_helpers import box

    from omniocr.fusion.align import Member, Region
    from omniocr.fusion.arbitrate import arbitrate

    prefix = {"historical": "原", "party": "甲方"}.get(case, "")
    suffix = "-26-04" if case == "short" else "-2072-006"
    left = prefix + heading + ":馈" + suffix
    right = prefix + heading + "：KG" + suffix
    if case == "reversed":
        left, right = right, left
    if case == "different_digits":
        left = left.replace("006", "009")
    if case == "different_heading":
        left = left.replace(heading, "本合同编码")
    if case == "another_latin":
        left = left.replace("馈", "KC")
    a = Member("a", "E09", "tesseract", left, box(113, 564, 741, 611), 0)
    b = Member(
        "b",
        "E10",
        "tesseract" if case == "shared" else "ppocrv5-mobile",
        right,
        box(110, 100, 752, 120) if case == "offset" else box(108, 558, 750, 615),
        1,
    )
    decision = arbitrate(
        Region("r", [a, b], "text_only" if case == "unlocated" else "spatial"),
        accept=lambda _: True,
        trusted_native="E09" if case == "native" else None,
    )
    assert decision.text == (right if case == "spatial" else left)
    assert decision.status == "needs_review" and decision.support == 1
    assert {decision.text, decision.alternatives[0]["text"]} == {left, right}
    assert ("printed_contract_tie_break" in decision.reasons) == (case in {"spatial", "reversed"})
