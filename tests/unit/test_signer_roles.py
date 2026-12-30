"""A signing label may establish a literal candidate, never proof of execution."""

import pytest
from tests.unit.extraction_helpers import Builder, page_artifacts
from tests.unit.test_contract_names import SCHEMA, fields

from omniocr.extraction.grounding import GroundingContext, ground
from omniocr.extraction.parse import Proposal


@pytest.mark.parametrize("label", ["签署人", "签约人", "甲方签署人", "签约人(乙方)", "甲方（签署人）"])
def test_named_signing_slot_is_review_only(label):
    f = fields(f"{label}： 欧阳清  联系电话：123")["signer"]
    assert f["normalized"] == f["raw"] == "欧阳清"
    assert f["provenance"]["label"] == label
    assert f["disposition"] == "needs_review" and "CONTRACT_SIGNING_ROLE" in f["reasons"]


@pytest.mark.parametrize(
    "line",
    [
        "签署人：请签名",
        "签署人：授权代表",
        "签约人：张宁公司",
        "签约人：待定",
        "签署人：无",
        "签署人：详见附件",
        "签署人：（盖章）",
        "签约人：双方代表",
        "签约人：签字盖章",
        "签署人 张宁",
        "原签署人：张宁",
        "签署人：张宁、李青",
        "签约人：王*宁",
        "签署人：李青 123",
        "甲方授权代表：李青",
        "项目负责人：李青",
        "签署人：",
        "甲方（签约人）：",
    ],
)
def test_no_implicit_signature_or_stacked_alias(line):
    f = fields(line, "钱明")["signer"]
    assert f["normalized"] is None and not f["evidence"]


@pytest.mark.parametrize(
    ("line", "value"),
    [
        ("授权代理人：李安", "李安"),
        ("签署人：王东林", "王东"),
        ("签约人：待确认", "待确认"),
        ("原签署人：周敏", "周敏"),
        ("签署人：陈林（签字）", "陈林"),
    ],
)
def test_external_proposal_still_requires_the_whole_eligible_slot(line, value):
    rev = Builder([[line]]).build()
    ctx = GroundingContext.build(rev, page_artifacts(rev), SCHEMA)
    proposal = Proposal("model", 0, "signer", "signer", None, value, ("p0-l0",), None)
    assert not ground(proposal, SCHEMA.by_path()["signer"], ctx).supported


def test_competing_sides_keep_both_exact_citations():
    f = fields("甲方签署人：刘洋  乙方签约人：潘宁")["signer"]
    assert f["disposition"] == "needs_review" and "FIELD_CONFLICT" in f["reasons"]
    assert {f["normalized"], f["alternatives"][0]["value"]} == {"刘洋", "潘宁"}
    assert f["evidence"][0]["text_span"] != f["alternatives"][0]["citation"]["text_span"]


def _pages(*lines):
    rev = Builder(list(lines)).build()
    return dict(
        document=rev.model_dump(mode="json"),
        page_artifacts={str(i): v for i, v in page_artifacts(rev).items()},
    )


def test_signer_points_to_both_slots_without_copying_sensitive_text():
    from omniocr.review.clues import page_clues

    bundle = _pages(
        ["双方签字后生效。", "委托代理人：陈某"],
        ["甲方（盖章）", "授权代表（签字）：", "乙方（盖章）", "授权代表（签 字）："],
    )
    hits = page_clues(bundle, "signer")
    assert len(hits) == 6 and "陈某" not in str(hits)
    assert [h["signing_hint"] for h in hits] == ["slot", "slot", "role", "seal", "seal", "clause"]
    assert [h["context_atom"] for h in hits[:2]] == ["p1-l1", "p1-l3"]
    del bundle["page_artifacts"]["1"]
    assert all(h["page_index"] == 0 for h in page_clues(bundle, "signer"))


def test_limit_signing_hints_and_require_image_locations():
    from omniocr.review.clues import page_clues

    bundle = _pages(["签约人：" for _ in range(9)], ["签署人："])
    next(a for a in bundle["document"]["pages"][0]["atoms"] if a["kind"] == "line")["polygon"] = None
    hits = page_clues(bundle, "signer")
    assert len(hits) == 6 and hits[0]["context_atom"] == "p0-l1"


def test_pricing_basis_is_only_a_fallback():
    from omniocr.review.clues import page_clues

    bundle = _pages(["费率 5%"], ["单价 325.00元"], ["合同总价：1,625.00元"])
    hits = page_clues(bundle, "amount")
    assert hits[0] == dict(page_index=2, term="合同总价")
    assert all(h["pricing_basis"] and h["context_atom"] for h in hits[1:])
    assert len(hits) == 3


@pytest.mark.parametrize(
    "value", ["服务费乘以约定费率", "服务费×费率，按实结算", "200元／人", "单价×数量", "200元×实际人数"]
)
@pytest.mark.parametrize("lead", ["合同金额：", "合同金额为"])
def test_formula_preserves_the_raw_clause_and_holds_the_total(value, lead):
    f = fields(lead + value)["amount"]
    assert f["evidence"][0]["text_span"] == [len(lead), len(lead + value)]
    assert f["normalized"] is None and f["raw"] == value
    assert f["disposition"] == "needs_review" and "AMOUNT_PRICING_FORMULA" in f["reasons"]


@pytest.mark.parametrize(
    "value",
    [
        "240元/件",
        "240 元 × 数量",
        "总量÷240",
        "240乘以人数",
        "数量*240元",
        "费率为240%",
        "240元／人",
        "240元 x 20",
    ],
)
def test_model_cannot_promote_an_operand(value):
    rev = Builder([["合同总价：" + value]]).build()
    ctx = GroundingContext.build(rev, page_artifacts(rev), SCHEMA)
    p = Proposal("model", 0, "amount", "amount", None, "240", ("p0-l0",), None)
    assert not ground(p, SCHEMA.by_path()["amount"], ctx).supported


def test_numbered_formula_does_not_displace_a_separate_total():
    f = fields("合同金额：单价×数量", "合同总价：4820.00元")["amount"]
    assert f["normalized"] == "4820.00" and "AMOUNT_PRICING_FORMULA" not in f["reasons"]


@pytest.mark.parametrize("title", ["总经理", "董事长", "自然人", "身份证", "盖公章", "委托人"])
def test_title_is_not_a_person_name(title):
    assert fields("签约人：" + title)["signer"]["raw"] is None


def test_literal_name_can_start_with_ying():
    assert fields("签署人：应晨")["signer"]["raw"] == "应晨"


def test_currency_on_a_unit_price_does_not_outrank_the_total_label():
    from omniocr.review.clues import page_clues

    doc = _pages(["服务费单价人民币 180.00元"], ["合同总价："], ["总价：人民币 540.00元，单价另列"])
    cues = page_clues(doc, "amount")
    assert [c["page_index"] for c in cues] == [2, 1, 0]
    assert cues[-1] == dict(page_index=0, term="单价", pricing_basis=True, context_atom="p0-l0")
