"""A tax-inclusive marker is evidence only when it belongs to this exact gross pair."""

import pytest
from tests.unit.extraction_helpers import Builder, box, page_artifacts
from tests.unit.test_contract_names import ENV, SCHEMA, fields

from omniocr.extraction.engine import ExtractionEngine
from omniocr.extraction.grounding import GroundingContext, ground
from omniocr.extraction.parse import Proposal
from omniocr.extraction.providers import RulesProvider
from omniocr.grounding.verify import PageArtifact, VerificationContext
from omniocr.pipeline.runner import Runner, StageFailure

HEAD = "3.7 本合同价格为人民币（大写）"
WORDS = "叁万肆仟伍佰陆拾柒元捌角玖分"
NUMBER = "（￥34,567.89元）"
TAX = "（含税）"


@pytest.mark.parametrize(
    "body",
    [
        [HEAD + WORDS + NUMBER, TAX],
        [HEAD + WORDS, NUMBER, TAX + "。"],
        [HEAD + WORDS[:3], WORDS[3:] + NUMBER, TAX],
        [HEAD + WORDS, NUMBER[:-1], "）" + TAX + "，其中，不含税价格人民币___叁万"],
        [HEAD + WORDS + NUMBER, "(含税)，其中不含税价为30000元，税额为4567.89元。"],
    ],
)
def test_precise_marker(body):
    f = fields(*body)["amount"]
    assert f["raw"] == "￥34,567.89元" and f["normalized"] == "34567.89", f
    assert f["disposition"] == "needs_review" and "CNY_TAX_MARKER_SEPARATE" in f["reasons"]
    check = f["cny_check"]
    assert check["status"] == "match"
    marker = check["tax_marker"]
    assert marker["raw"] in body[-1] and marker["raw"] in (TAX, "(含税)")
    assert marker["citation"]["atom_id"].startswith("p0-l" + str(len(body) - 1))
    assert marker["citation"]["text_span"][0] >= f["evidence"][0]["text_span"][1]


@pytest.mark.parametrize(
    "suffix",
    [
        "（未税）",
        "（不含税）",
        "（含税）另付尾款",
        "（含税）美元",
        "支付（含税）",
        "（含税）/月",
        "（含税）（含税）",
        "（含税）至",
        "（含税），首付款",
        "（含税），其中不含税价格人民币1美元",
    ],
)
def test_non_total_suffix(suffix):
    assert not fields(HEAD + WORDS, NUMBER, suffix)["amount"]["normalized"]


@pytest.mark.parametrize("change", ["different_digits", "tax_mismatch", "broken_words"])
def test_hold_on_contradiction(change):
    word = WORDS if change != "broken_words" else WORDS.replace("万", "万万")
    number = NUMBER if change != "different_digits" else NUMBER.replace("567", "568")
    suffix = TAX + ("，其中不含税价为30000元，税额为4000元。" if change == "tax_mismatch" else "")
    f = fields(HEAD + word, number, suffix)["amount"]
    assert not f["normalized"] and f["disposition"] == "needs_review"
    assert {"CNY_WORDS_UNREADABLE", "CNY_TAX_MISMATCH", "CNY_WORDS_MISMATCH"} & set(f["reasons"])


@pytest.mark.parametrize(
    "case",
    [
        "right",
        "far",
        "different_page",
        "different_parent",
        "column",
        "overlap",
        "truncated",
        "missing",
        "reverse",
    ],
)
def test_aligned_geometry(case):
    rev = Builder(
        [[HEAD + WORDS, NUMBER, TAX]] if case != "different_page" else [[HEAD + WORDS, NUMBER], [TAX]]
    ).build()
    lines = [a for page in rev.pages for a in page.atoms if a.kind == "line"]
    overrides = {
        "right": {"polygon": box(10 + len(NUMBER) * 12 + 3, 41, 240, 61)},
        "far": {"polygon": box(10, 125, 82, 145)},
        "column": {"polygon": box(338, 39, 416, 61)},
        "overlap": {"polygon": box(12, 40, 52, 60)},
        "missing": {"polygon": None},
        "different_parent": {"parent_id": "other"},
        "reverse": {"reading_order": 0},
    }
    if case in overrides:
        atoms = rev.pages[0].atoms
        if case == "different_parent":
            atoms.append(atoms[0].model_copy(update={"atom_id": "other"}))
        atoms[atoms.index(lines[2])] = lines[2].model_copy(update=overrides[case])
    ctx = GroundingContext.build(rev, page_artifacts(rev), SCHEMA)
    value = "￥34,567.89元" if case != "truncated" else "567.89"
    proposal = Proposal("model", 0, "amount", "amount", None, value, (lines[1].atom_id,), None)
    assert ground(proposal, SCHEMA.by_path()["amount"], ctx).supported == (case == "right")


@pytest.mark.parametrize("change", ["valid", "strip", "changed", "page", "raw", "auto", "removed_hold"])
def test_fenced_marker(change):
    rev = Builder([[HEAD + WORDS, NUMBER, TAX]]).build()
    art = page_artifacts(rev)
    result = ExtractionEngine(SCHEMA, [RulesProvider()]).run(rev, art, ENV)
    f = next(f for f in result.fields if f["name"] == "amount")
    ctx = VerificationContext("t", "t", rev, {0: PageArtifact(art[0], rev.pages[0].render_sha256)}, {})
    if change == "valid":
        assert Runner._field_reviews(rev, [f], ctx, set())[0]["target"] == "field:amount"
        return
    marker = f["cny_check"]["tax_marker"]
    if change == "strip":
        del f["cny_check"]["tax_marker"]
    if change == "changed":
        marker["citation"]["revision"] += 1
    if change == "page":
        marker["citation"]["page_index"] += 1
    if change == "raw":
        marker["raw"] = "（未税）"
    if change == "auto":
        f["disposition"] = "accepted"
    if change == "removed_hold":
        f["reasons"].remove("CNY_TAX_MARKER_SEPARATE")
    with pytest.raises(StageFailure):
        Runner._field_reviews(rev, [f], ctx, set())


@pytest.mark.parametrize("two_rows", [True, False])
def test_existing_complete_total_keeps_evidence_unless_contradicted(two_rows):
    first = "合同总价为人民币（大写）" + WORDS
    body = [first, NUMBER] if two_rows else [first + NUMBER]
    original = fields(*body)["amount"]
    assert original["normalized"] == "34567.89"
    observed = fields(*body, TAX)["amount"]
    for key in ("raw", "normalized", "reasons", "disposition", "cny_check", "evidence"):
        assert observed[key] == original[key]
    contradicted = fields(*body, TAX + "，其中不含税价为30000元，税额为4100元。")["amount"]
    assert "CNY_TAX_MISMATCH" in contradicted["reasons"]
    assert not contradicted["normalized"]
