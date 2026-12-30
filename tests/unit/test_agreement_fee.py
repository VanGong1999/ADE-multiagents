"""A fee draft is usable only with a complete scope and exact CNY cross-check."""

import pytest
from tests.unit.extraction_helpers import Builder, page_artifacts
from tests.unit.test_contract_names import SCHEMA, fields

from omniocr.extraction.grounding import GroundingContext, ground
from omniocr.extraction.parse import Proposal

HEAD = "本协议费用总额为人民币__12,500.00元（含税），（大写_壹万贰仟"
TAIL = "伍佰元整）。"


@pytest.mark.parametrize("wrapped", [True, False])
def test_exact_agreement_total_preserves_literal_citations(wrapped):
    parts = [HEAD, TAIL] if wrapped else [HEAD + TAIL]
    f = fields(*parts)["amount"]
    assert f["normalized"] == "12500.00"
    assert f["raw"] == "12,500.00元"
    assert f["disposition"] == "needs_review"
    assert f["p_correct"] is None
    check = f["cny_check"]
    assert check["status"] == "match"
    assert check["raw"] == ("壹万贰仟" if wrapped else "壹万贰仟伍佰元整")
    if wrapped:
        assert check["continuation"]["raw"] == "伍佰元整"
        assert check["continuation"]["citation"]["atom_id"] != check["citation"]["atom_id"]
    else:
        assert "continuation" not in check


@pytest.mark.parametrize(
    "head,tail,status,reason",
    [
        (HEAD, "陆佰元整）。", "mismatch", "CNY_WORDS_MISMATCH"),
        (HEAD.replace("贰", "武"), TAIL, "unreadable", "CNY_WORDS_UNREADABLE"),
        (HEAD.replace("为", "为（附）"), TAIL, "match", "CNY_AGREEMENT_SCOPE"),
        (HEAD, "伍佰元整），增值税税率另行确定。", "match", "CNY_AGREEMENT_SCOPE"),
    ],
)
def test_incomplete_scope_or_damaged_words_require_review(head, tail, status, reason):
    f = fields(head, tail)["amount"]
    assert f["normalized"] is None and f["disposition"] == "needs_review"
    assert f["cny_check"]["status"] == status
    assert reason in f["reasons"]
    assert f["evidence"]


@pytest.mark.parametrize(
    "head,tail",
    [
        ("上一份" + HEAD, TAIL),
        (HEAD.replace("费用", "分期费用"), TAIL),
        (HEAD.replace("为", "为暂估"), TAIL),
        (HEAD.replace("含税", "不含税"), TAIL),
        (HEAD.replace("12,500", "1 2500"), TAIL),
        (HEAD, "伍佰元整），另加500元。"),
        (HEAD, "伍佰元整），首期支付。"),
        (HEAD, ""),
    ],
)
def test_ineligible_amounts_never_become_agreement_totals(head, tail):
    f = fields(head, tail)["amount"]
    assert f["normalized"] is None
    assert not f.get("cny_check")


def test_disallow_cross_page_completion_and_model_substrings():
    for pages, raw in [([[HEAD], [TAIL]], "12,500.00元"), ([[HEAD, TAIL]], "500.00元")]:
        rev = Builder(pages).build()
        ctx = GroundingContext.build(rev, page_artifacts(rev), SCHEMA)
        line = next(a for a in rev.pages[0].atoms if a.kind == "line")
        p = Proposal("model", 0, "amount", "amount", None, raw, (line.atom_id,), None)
        assert not ground(p, SCHEMA.by_path()["amount"], ctx).supported


@pytest.mark.parametrize(
    "attack", ["none", "omit", "overwrite", "remove_reason", "label", "move", "ignore_tail"]
)
def test_namespaced_fee_must_survive_verification(attack):
    from tests.unit.test_printed_contract_forms import price

    from omniocr.operations.splits import namespace_fields
    from omniocr.pipeline.runner import Runner, StageFailure

    doc, ctx, f = price([HEAD, TAIL[:-1] + "，税率按附件。"])
    namespace_fields([f], 2)
    assert "CNY_AGREEMENT_SCOPE" in f["reasons"] and f["normalized"] is None
    if attack == "none":
        [item] = Runner._field_reviews(doc, [f], ctx, set())
        assert item["target"] == "field:records[2].amount"
        return
    if attack == "omit":
        del f["cny_check"]
    elif attack == "overwrite":
        f["normalized"] = "12500.00"
    elif attack == "remove_reason":
        f["reasons"].remove("CNY_AGREEMENT_SCOPE")
    elif attack == "label":
        f["provenance"]["label"] = "合同金额"
    elif attack == "move":
        f["cny_check"]["continuation"]["citation"] = f["evidence"][0]
    elif attack == "ignore_tail":
        del f["cny_check"]["continuation"]
    with pytest.raises(StageFailure):
        Runner._field_reviews(doc, [f], ctx, set())


def test_unattributed_tax_crop_is_never_a_second_source():
    from omniocr.repair.mobile_band import price_reading

    first = [(0, 2), (100, 2), (100, 22), (0, 22)]
    second = [(x, y + 23) for x, y in first]
    wrong = [(x + 130, y) for x, y in second]
    lines = [HEAD, TAIL]
    assert price_reading(lines, [first, second], agreement=True) == {
        "status": "unpaired",
        "digits": "12,500.00",
    }
    for bounds in [None, [], [first, wrong], [first, first], [second, first]]:
        assert price_reading(lines, bounds, agreement=True) == {"status": "region_only"}
    assert price_reading(lines * 2, [first, second] * 2, agreement=True) == {"status": "region_only"}


@pytest.mark.parametrize("bad", ["为每月", "为预估", "为首期支付", "为美元", "为暂定"])
def test_qualified_prefix_cannot_supply_an_agreement_total(bad):
    from omniocr.extraction.contract_price import agreement_fee

    assert agreement_fee(HEAD.replace("为", bad), TAIL) is None


@pytest.mark.parametrize("suffix", ["，每期支付。", "另行加收服务费。", "，不含税金额以清单为准。"])
def test_following_qualification_with_open_clause_keeps_digits_on_hold(suffix):
    from tests.unit.test_printed_contract_forms import price

    from omniocr.pipeline.runner import Runner

    doc, ctx, f = price([HEAD, TAIL.removesuffix("。"), suffix])
    assert f["normalized"] is None
    assert f["cny_check"]["status"] == "match"
    assert "CNY_AGREEMENT_SCOPE" in Runner._field_reviews(doc, [f], ctx, set())[0]["reasons"]
