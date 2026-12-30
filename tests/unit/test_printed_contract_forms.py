"""CNY form amounts must survive rule extraction, model grounding and ADE replay."""

from copy import deepcopy
from types import SimpleNamespace

import pytest
from tests.unit.extraction_helpers import Builder, page_artifacts
from tests.unit.test_contract_names import ENV, SCHEMA, fields

from omniocr.extraction.engine import ExtractionEngine
from omniocr.extraction.grounding import GroundingContext, ground
from omniocr.extraction.parse import Proposal
from omniocr.extraction.providers import RulesProvider
from omniocr.grounding.verify import PageArtifact, VerificationContext
from omniocr.pipeline.runner import Runner, StageFailure
from omniocr.review.batch import FORMAT_ISSUES
from omniocr.review.clues import split_price
from omniocr.review.handoff import _printed_tax

GROSS = "4.2 本合同费用总额为人民币_2,420.00元（含税）"
DETAIL = "，其中，不含税价格为2200元，税额为220元。"
BAD = GROSS + DETAIL.replace("220元", "22元")


@pytest.mark.parametrize(
    ("text", "raw", "amount"),
    [
        (GROSS, "2,420.00元", "2420.00"),
        (GROSS + DETAIL, "2,420.00元", "2420.00"),
        ("本合同含税总额为人民币 12,000.00元", "人民币 12,000.00元", "12000.00"),
        ("合同总额：￥１４００元(含税)。", "￥１４００元", "1400"),
        ("本协议总金额：人民币_1190元（含税）", "1190元", "1190"),
        ("本合同总价为￥200.00元（含税），其中不含税价180元，税额20元。", "￥200.00元", "200.00"),
        ("合同金额：人民币12, 345.00元", "人民币12, 345.00元", "12345.00"),
    ],
)
def test_form_offsets_and_amount(text, raw, amount):
    f = fields(text)["amount"]
    assert (f["raw"], f["normalized"], f["disposition"]) == (raw, amount, "needs_review")
    assert ("AMOUNT_FORM_REVIEW" in f["reasons"]) == ("_" in text)
    assert text[slice(*f["evidence"][0]["text_span"])] == raw


@pytest.mark.parametrize(
    "text",
    [
        GROSS.replace("费用总额", "预付款总额"),
        GROSS.replace("含税", "不含税"),
        "预计" + GROSS,
        GROSS + "，另加100元",
        GROSS.replace("元", "万元"),
        GROSS.replace("人民币", "美元"),
        GROSS.replace("费用总额", "费用单价"),
        BAD,
        GROSS + "，",
    ],
)
def test_closed_scope_only(text):
    assert fields(text)["amount"]["normalized"] is None


@pytest.mark.parametrize(
    "text", ["合同总金额：人民币1 300 200 元", "合同总金额：12 345.00元", "合同金额：１２　３４５元"]
)
def test_no_join_of_unmarked_digits(text):
    f = fields(text)["amount"]
    assert f["normalized"] is None
    assert "AMOUNT_FRAGMENTED_DIGITS" in f["reasons"]


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("合同总金额：12 345.00元", "12"),
        ("合同总金额：12 345.00元", "345.00元"),
        (GROSS + DETAIL, "2200元"),
        (GROSS + DETAIL, "220元"),
        (GROSS + DETAIL, "420.00"),
    ],
)
def test_no_model_clipping(text, value):
    rev = Builder([[text]]).build()
    ctx = GroundingContext.build(rev, page_artifacts(rev), SCHEMA)
    candidate = Proposal("model", 0, "amount", "amount", None, value, ("p0-l0",), None)
    assert not ground(candidate, SCHEMA.by_path()["amount"], ctx).supported


def test_model_without_unit_must_resolve_the_entire_printed_token():
    rev = Builder([[GROSS + DETAIL]]).build()
    ctx = GroundingContext.build(rev, page_artifacts(rev), SCHEMA)
    candidate = Proposal("model", 0, "amount", "amount", None, "2,420.00", ("p0-l0",), None)
    result = ground(candidate, SCHEMA.by_path()["amount"], ctx)
    assert result.supported and result.raw == "2,420.00元" and result.kind == "normalized"
    assert (GROSS + DETAIL)[slice(*result.evidence[0].text_span)] == result.raw


@pytest.mark.parametrize("end", ["123,", "１，", "123", "1."])
def test_no_draft_for_thousands_suffix(end):
    assert split_price("本合同价格为人民币（大写）壹拾万元整（￥" + end, "345.00）（含税），") is None


def price(lines):
    rev = Builder([lines]).build()
    art = page_artifacts(rev)
    result = ExtractionEngine(SCHEMA, [RulesProvider()]).run(rev, art, ENV)
    f = next(f for f in result.fields if f["name"] == "amount")
    ctx = VerificationContext("t", "t", rev, {0: PageArtifact(art[0], rev.pages[0].render_sha256)}, {})
    return rev, ctx, f


@pytest.mark.parametrize(
    ("lines", "hold"),
    [
        ([BAD], "CNY_TAX_MISMATCH"),
        ([GROSS + "，", "其中包含额外费用。"], "AMOUNT_CLAUSE_CONTINUES"),
        (["合同总金额：３ ０００元"], "AMOUNT_FRAGMENTED_DIGITS"),
        (["合同总金额：105元（大写：壹佰元整）"], "CNY_WORDS_MISMATCH"),
        (["合同总金额：105元", "金额大写：壹佰元整"], "CNY_WORDS_MISMATCH"),
        ([GROSS, "金额大写：壹佰元整"], "CNY_WORDS_MISMATCH"),
    ],
)
def test_handoff_does_not_erase_veto(lines, hold):
    rev, ctx, f = price(lines)
    assert hold in f["reasons"] and f["normalized"] is None
    assert hold in Runner._field_reviews(rev, [f], ctx, set())[0]["reasons"]
    for change in ("reason", "restore", "omit"):
        altered = deepcopy(f)
        if change == "reason":
            altered["reasons"].remove(hold)
        elif change == "restore":
            altered["normalized"] = "105"
        elif altered.pop("cny_check", None) is None:
            continue
        with pytest.raises(StageFailure):
            Runner._field_reviews(rev, [altered], ctx, set())


@pytest.mark.parametrize("valid", [True, False])
def test_equation_binds_visible_line_only(valid):
    rev, _, f = price([GROSS + DETAIL if valid else BAD])
    item = SimpleNamespace(atom_id="p0-l0", target="field:amount")
    bundle = {"fields": [f], "document": rev.model_dump(mode="json")}
    detail, digest = _printed_tax(bundle, item)
    assert detail["tax_status"] == ("match" if valid else "mismatch")
    assert detail["tax_sum"] == ("2420.00" if valid else "2222.00")
    assert len(digest) == 64
    assert not _printed_tax({**bundle, "split": True}, item)
    f["evidence"][0]["text_span"] = [0, 3]
    assert not _printed_tax(bundle, item)


def test_form_queue_coverage():
    assert {
        "AMOUNT_FORM_REVIEW",
        "DATE_STENCIL_REVIEW",
        "AMOUNT_FRAGMENTED_DIGITS",
        "AMOUNT_CLAUSE_CONTINUES",
    } <= FORMAT_ISSUES


@pytest.mark.parametrize(
    ("line", "fragment", "number"),
    [
        ("合同金额：18 800.00元", "800.00元", "800.00"),
        (GROSS + DETAIL, "220元", "220"),
        (GROSS + DETAIL, "2200元", "2200"),
        ("合同总价：1880元（人民币大写：壹仟捌佰捌拾元整）", "880元", "880"),
    ],
)
def test_replay_rejects_alternate_citation_in_actual_source(line, fragment, number):
    from omniocr.extraction.grounding import span_evidence

    rev, ctx, f = price([line])
    atom = next(a for a in rev.pages[0].atoms if a.atom_id == "p0-l0")
    start = line.index(fragment)
    ref = span_evidence(
        GroundingContext.build(rev, page_artifacts(rev), SCHEMA), atom, start, start + len(fragment)
    )
    f.pop("cny_check", None)
    f.update(raw=fragment, normalized=number, reasons=[], evidence=[ref.model_dump(mode="json")])
    with pytest.raises(StageFailure):
        Runner._field_reviews(rev, [f], ctx, set())


@pytest.mark.parametrize(
    ("line", "fragment"),
    [("19 005.00", "005.00"), ("12, 340.00", "340.00"), ("100 200", "100"), ("９９　００１", "００１")],
)
def test_manual_edit_cannot_quote_partial_digits(line, fragment):
    from omniocr.review.handoff import _line_citation

    bundle = {"page_artifacts": {"0": "visible"}, "document": {"text": line}}
    source = {"text": line, "text_span": [0, len(line)], "page_index": 0}
    assert not _line_citation(bundle, source, fragment)


@pytest.mark.parametrize(
    "sentence", ["合同金额由双方共同确认。", "合同总价由甲乙双方另行约定。", "本合同金额应由双方协商确定"]
)
def test_declaration_excludes_non_amount_prose(sentence):
    f = fields(sentence, "合同总价：52 600元")["amount"]
    assert f["raw"] == "52 600元" and "AMOUNT_FRAGMENTED_DIGITS" in f["reasons"]
    assert not f["alternatives"] and "FIELD_CONFLICT" not in f["reasons"]


def test_repeated_prose_does_not_hide_missing_digits():
    rev = Builder(
        [["本合同金额另见附件。"], ["本合同金额另见附件。"], ["合同总价：人民币7 660.00元"]]
    ).build()
    result = ExtractionEngine(SCHEMA, [RulesProvider()]).run(rev, page_artifacts(rev), ENV)
    f = next(v for v in result.fields if v["name"] == "amount")
    assert f["raw"] == "人民币7 660.00元" and f["normalized"] is None
    assert {"AMOUNT_FRAGMENTED_DIGITS", "FIELD_CONFLICT"} <= set(f["reasons"])
    assert f["evidence"][0]["page_index"] == 2
    assert {a["citation"]["page_index"] for a in f["alternatives"]} == {0, 1}


def test_split_columns_do_not_replace_intact_gross_candidate():
    f = fields("合同金额另见附表", "合同金额：62 100元", "合同总额为62200元（含税）")["amount"]
    assert f["raw"] == "62200元" and f["normalized"] == "62200"
    assert "FIELD_CONFLICT" in f["reasons"] and f["disposition"] == "needs_review"
