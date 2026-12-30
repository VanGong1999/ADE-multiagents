"""A printed role header can govern a compact total below it, with three distinct citations."""

from copy import deepcopy

import pytest
from tests.unit.extraction_helpers import Builder, box, page_artifacts
from tests.unit.test_contract_names import ENV, SCHEMA, fields

from omniocr.extraction.engine import ExtractionEngine
from omniocr.extraction.grounding import GroundingContext, ground
from omniocr.extraction.parse import Proposal
from omniocr.extraction.providers import RulesProvider
from omniocr.grounding.verify import PageArtifact, VerificationContext
from omniocr.pipeline.runner import Runner, StageFailure

TITLE = "4.2 本合同价格（技术服务费用）为人民币（大写）"
WORDS = "叁万壹仟元整"
DIGITS = "（￥31,000.00）（含税）"


@pytest.mark.parametrize(
    "rows",
    [
        [TITLE, WORDS, DIGITS],
        [TITLE, WORDS + DIGITS],
        ["合同总金额为人民币（大写）", WORDS + "（小写：31,000.00元）"],
        ["合同总价为", "31,000.00元（人民币大写叁万壹仟元整）"],
        ["技术服务费总额为人民币（大写）", WORDS, DIGITS + "，其中不含税价为30000元，税额为1000元。"],
    ],
)
def test_complete_contract_fields(rows):
    f = fields(*rows)["amount"]
    assert f["normalized"] == "31000.00" and f["disposition"] == "needs_review"
    check = f["cny_check"]
    assert check["raw"] == WORDS and check["status"] == "match"
    assert check["header"]["raw"] == rows[0]
    assert check["header"]["citation"]["atom_id"].startswith("p0-l0")
    assert check["citation"]["atom_id"].startswith("p0-l1")
    assert f["evidence"][0]["atom_id"].startswith(f"p0-l{len(rows) - 1}")


@pytest.mark.parametrize(
    "word,tail,reason",
    [
        ("叁万贰仟元整", DIGITS, "CNY_WORDS_MISMATCH"),
        ("叁万万壹仟元整", DIGITS, "CNY_WORDS_UNREADABLE"),
        (WORDS, DIGITS + "，其中不含税价为30000元，税额为800元。", "CNY_TAX_MISMATCH"),
    ],
)
def test_stacked_veto(word, tail, reason):
    item = fields(TITLE, word, tail)["amount"]
    assert item["normalized"] is None and reason in item["reasons"]


@pytest.mark.parametrize(
    "lines",
    [
        ["预付" + TITLE, WORDS, DIGITS],
        [TITLE, "首期" + WORDS, DIGITS],
        [TITLE, WORDS, "尾款" + DIGITS],
        [TITLE, WORDS + "（￥31,", "000.00）（含税）"],
        [TITLE, "叁万", "壹仟元整" + DIGITS],
        [TITLE, WORDS, DIGITS + "另计服务费"],
        [TITLE, WORDS, DIGITS.replace("￥", "Y")],
        [TITLE, WORDS, DIGITS.replace("含税", "不含税")],
        [TITLE, WORDS, "首付", DIGITS],
        [TITLE.replace("服务费用", "服务单价"), WORDS, DIGITS],
    ],
)
def test_no_stitching_across_payment_or_units(lines):
    assert fields(*lines)["amount"]["normalized"] is None


@pytest.mark.parametrize(
    "mode",
    ["off_axis", "gap", "bridge", "overlap", "no_page", "clipped", "different_page", "missing_polygon"],
)
def test_reject_accidental_ownership(mode):
    rev = Builder(
        [[TITLE, WORDS, DIGITS]] if mode != "different_page" else [[TITLE], [WORDS, DIGITS]]
    ).build()
    lines = [a for p in rev.pages for a in p.atoms if a.kind == "line"]
    permutations = {
        "off_axis": [box(450, 10, 511, 30), box(40, 40, 190, 60), box(10, 70, 160, 90)],
        "gap": [box(40, 10, 190, 30), box(40, 120, 190, 140), box(10, 150, 160, 170)],
        "bridge": [box(40, 10, 190, 30), box(40, 40, 440, 60), box(310, 70, 460, 90)],
        "overlap": [box(40, 10, 190, 30), box(40, 11, 190, 31), box(10, 35, 160, 55)],
        "missing_polygon": [None, box(40, 40, 190, 60), box(10, 70, 160, 90)],
    }
    if mode in permutations:
        atoms = rev.pages[0].atoms
        for line, poly in zip(lines, permutations[mode], strict=True):
            atoms[atoms.index(line)] = line.model_copy(update={"polygon": poly})
    ctx = GroundingContext.build(rev, {} if mode == "no_page" else page_artifacts(rev), SCHEMA)
    value = "31,000.00" if mode == "clipped" else "￥31,000.00"
    proposal = Proposal("model", 0, "amount", "amount", None, value, (lines[-1].atom_id,), None)
    assert not ground(proposal, SCHEMA.by_path()["amount"], ctx).supported


@pytest.mark.parametrize("change", ["valid", "strip", "duplicate", "site", "text", "normalized", "status"])
def test_verify_reconstructs_printed_clause(change):
    rev = Builder([[TITLE, WORDS, DIGITS, TITLE]]).build()
    art = page_artifacts(rev)
    result = ExtractionEngine(SCHEMA, [RulesProvider()]).run(rev, art, ENV)
    f = deepcopy(next(f for f in result.fields if f["name"] == "amount"))
    ctx = VerificationContext("t", "t", rev, {0: PageArtifact(art[0], rev.pages[0].render_sha256)}, {})
    if change == "valid":
        assert Runner._field_reviews(rev, [f], ctx, set())[0]["target"] == "field:amount"
        return
    check = f["cny_check"]
    header = check["header"]
    if change == "strip":
        del check["header"]
    if change == "duplicate":
        h = next(a for a in rev.pages[0].atoms if a.atom_id == "p0-l3")
        from omniocr.extraction.grounding import span_evidence

        header["citation"] = span_evidence(
            GroundingContext.build(rev, art, SCHEMA), h, 0, len(h.text)
        ).model_dump(mode="json")
    if change == "site":
        header["citation"]["revision"] += 1
    if change == "text":
        header["raw"] = "首付金额"
    if change == "normalized":
        f["normalized"] = "32000.00"
    if change == "status":
        check["status"] = "mismatch"
    with pytest.raises(StageFailure):
        Runner._field_reviews(rev, [f], ctx, set())


@pytest.mark.parametrize("mode", ["held", "missing_check", "missing_tax_hold", "swapped_text"])
def test_cross_line_finalization_preserves_holds(mode):
    tail = DIGITS + "，其中不含税价为30000元，税额为1001元。" if mode == "missing_tax_hold" else DIGITS
    rev = Builder([[TITLE, WORDS, tail]]).build()
    if mode == "held":
        next(a for a in rev.pages[0].atoms if a.text == tail).attributes["amount_digit_alert"] = True
    art = page_artifacts(rev)
    result = ExtractionEngine(SCHEMA, [RulesProvider()]).run(rev, art, ENV)
    f = next(f for f in result.fields if f["name"] == "amount")
    ctx = VerificationContext("t", "t", rev, {0: PageArtifact(art[0], rev.pages[0].render_sha256)}, {})
    if mode == "held":
        assert f["normalized"] is None and f["cny_check"]["status"] == "unreadable"
        assert "AMOUNT_DIGIT_COUNT_MISMATCH" in Runner._field_reviews(rev, [f], ctx, set())[0]["reasons"]
        return
    if mode == "missing_check":
        f.pop("cny_check")
    if mode == "swapped_text":
        f.update(raw="￥35,000.00", normalized="35000.00")
    if mode == "missing_tax_hold":
        assert "CNY_TAX_MISMATCH" in f["reasons"]
        f["normalized"] = "31000.00"
    with pytest.raises(StageFailure):
        Runner._field_reviews(rev, [f], ctx, set())
