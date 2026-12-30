"""Explicit tax-inclusive CNY totals with a single, canonical written source."""

from dataclasses import replace

import pytest
from tests.unit.extraction_helpers import Builder, box, page_artifacts
from tests.unit.test_contract_names import ENV, SCHEMA, fields

from omniocr.extraction.engine import ExtractionEngine
from omniocr.extraction.grounding import GroundingContext, ground
from omniocr.extraction.parse import Proposal
from omniocr.extraction.providers import RulesProvider
from omniocr.fusion.align import Member, Region
from omniocr.fusion.arbitrate import arbitrate
from omniocr.grounding.verify import PageArtifact, VerificationContext
from omniocr.pipeline.runner import Runner, StageFailure

PRICE = "壹拾万零陆佰叁拾伍元整"
HEADING = "4.1 本合同含税总金额为人民币（大写）"
ROW = HEADING + PRICE + "。"


@pytest.mark.parametrize(
    "pattern",
    [
        "1.8 本合同含税总价为人民币（大写）{}。",
        "合同含税总金额（大写）：人民币{}",
        "合同价税合计：人民币(大写){}",
        "本合同价格为人民币（大写）{}（含税）。",
        "合同金额（含税）：人民币（大写）：{}",
    ],
)
@pytest.mark.parametrize(
    "literal,value", [(PRICE, "100635.00"), ("肆万零贰元伍角柒分", "40002.57"), ("玖仟捌佰圆正", "9800.00")]
)
def test_extract_only_exact_spelling(pattern, literal, value):
    text = pattern.format(literal)
    f = fields(text)["amount"]
    assert f["normalized"] == value and f["raw"] == literal
    assert f["disposition"] == "needs_review" and "CNY_WORDS_ONLY" in f["reasons"]
    assert f["provenance"]["normalizer"] == "cny_capitals_v1"
    assert f["evidence"][0]["text_span"] == [text.index(literal), text.index(literal) + len(literal)]
    assert "cny_check" not in f and f["p_correct"] is None


@pytest.mark.parametrize(
    "row",
    [
        ROW.replace("含税", ""),
        ROW.replace("含税", "不含税"),
        ROW.replace("壹拾", "壹佰拾"),
        ROW.replace("伍", "五"),
        ROW.replace("陆", "陆陆"),
        ROW.replace("元整", "元"),
        ROW.replace("元整", "美元整"),
        ROW.replace("人民币", "港币"),
        ROW.replace("大写", "小写"),
        ROW.replace("零", ""),
        ROW.replace("陆", "□"),
        "暂定" + ROW,
        "预付" + ROW,
        ROW + "另付调整款",
        ROW[:-1] + "/期",
        ROW[:-1] + "至贰拾万元整",
        ROW[:-1] + "（￥10",
        "本合同价格为人民币（大写）壹万伍仟元整",
    ],
)
def test_no_guess_from_a_qualified_or_damaged_line(row):
    assert not fields(row)["amount"]["normalized"]


@pytest.mark.parametrize(
    "line", ["（小写）￥9000", "不含税", "（￥120）", "，另计安装费", "105000.00", "/月"]
)
def test_nearby_figures_or_qualifications_block_standalone_conversion(line):
    f = fields(ROW, line)["amount"]
    assert "CNY_WORDS_ONLY" not in f["reasons"] and not f["normalized"]


@pytest.mark.parametrize("raw", ["100635.00", "陆佰叁拾伍元整", "壹拾万", "壹拾万零陆佰叁拾伍元"])
def test_model_cannot_claim_only_a_suffix_or_a_calculation(raw):
    rev = Builder([[ROW]]).build()
    ctx = GroundingContext.build(rev, page_artifacts(rev), SCHEMA)
    proposal = Proposal("model", 0, "amount", "amount", None, raw, ("p0-l0",), None)
    assert not ground(proposal, SCHEMA.by_path()["amount"], ctx).supported


def test_genuine_pair_has_priority_and_duplicate_disagreement_is_retained():
    paired = "本合同总价为人民币（大写）" + PRICE + "（￥100,635.00）。"
    f = fields(ROW, paired)["amount"]
    assert f["raw"] == "￥100,635.00" and f["cny_check"]["status"] == "match"
    other = fields(ROW, ROW.replace("叁", "肆"))["amount"]
    assert "FIELD_CONFLICT" in other["reasons"] and other["alternatives"][0]["value"] == "100645.00"


@pytest.mark.parametrize(
    "change",
    [
        "valid",
        "raw",
        "normalized",
        "normalizer",
        "label",
        "input",
        "no_reason",
        "critical",
        "missing",
        "accepted",
        "span",
        "omit",
    ],
)
def test_rebuild_untrusted_handoff(change):
    rev = Builder([[ROW]]).build()
    art = page_artifacts(rev)
    ctx = VerificationContext("t", "t", rev, {0: PageArtifact(art[0], rev.pages[0].render_sha256)}, {})
    result = ExtractionEngine(SCHEMA, [RulesProvider()]).run(rev, art, ENV)
    f = next(f for f in result.fields if f["name"] == "amount")
    if change == "valid":
        assert "CNY_WORDS_ONLY" in Runner._field_reviews(rev, [f], ctx, set())[0]["reasons"]
        return
    if change in ("raw", "normalized"):
        f[change] = "200.00"
    if change in ("normalizer", "input", "label"):
        f["provenance"][change] = "other"
    if change == "no_reason":
        f["reasons"].remove("CNY_WORDS_ONLY")
    if change == "omit":
        f["reasons"].remove("CRITICAL_FIELD_REQUIRES_REVIEW")
    if change == "critical":
        f["critical"] = False
    if change == "missing":
        f["evidence"] = []
    if change == "accepted":
        f["disposition"] = "accepted"
    if change == "span":
        f["evidence"][0]["text_span"][0] += 1
    with pytest.raises(StageFailure, match="standalone"):
        Runner._field_reviews(rev, [f], ctx, set())


@pytest.mark.parametrize(
    "bad,good", [(ROW.replace("叁", "参"), ROW), ("合同编号：SF-0 062", "合同编号：SF-0062")]
)
@pytest.mark.parametrize("case", ["aligned", "moved", "unlocalized", "native", "shared", "reversed", "other"])
def test_choose_whole_observed_line_only_for_valid_local_pair(bad, good, case):
    left = box(10, 15, 510, 50)
    right = box(11, 18, 509, 51) if case != "moved" else box(11, 105, 510, 133)
    a = Member("a", "E09", "tesseract", bad, left, 0)
    b = Member("b", "E10", "ppocrv5-mobile" if case != "shared" else "tesseract", good, right, 1)
    if case == "reversed":
        a, b = replace(a, text=b.text), replace(b, text=a.text)
    if case == "other":
        a = replace(a, text=good.replace("叁", "捌").replace("0062", "0067"))
    outcome = arbitrate(
        Region("r", [a, b], "text_only" if case == "unlocalized" else "spatial"),
        accept=lambda _: True,
        trusted_native="E09" if case == "native" else None,
    )
    assert outcome.chosen == (["b"] if case == "aligned" else ["a"])
    assert outcome.status == "needs_review" and outcome.support == 1
    assert ("printed_contract_tie_break" in outcome.reasons) == (case in ("aligned", "reversed"))
    assert {outcome.text, outcome.alternatives[0]["text"]} == {a.text, b.text}


@pytest.mark.parametrize(
    "suffix,cents", [("陆角整", "60"), ("伍角正", "50"), ("壹角", "10"), ("零陆分", "06"), ("整", "00")]
)
@pytest.mark.parametrize("same_line", [False, True])
@pytest.mark.parametrize("conflict", [True, False])
def test_pair_first_including_jiao(suffix, cents, same_line, conflict):
    from omniocr.repair.mobile_band import price_reading
    from omniocr.review.gross_readings import gross_sample

    words = "叁万玖仟伍佰捌拾壹元" + suffix
    first = "本合同含税总价为人民币（大写）" + words
    last = "（￥39,581." + ("68" if conflict else cents) + "）（含税）"
    rows = [first + last] if same_line else [first, last]
    field = fields(*rows)["amount"]
    status = "mismatch" if conflict else "match"
    assert field["cny_check"]["status"] == status
    assert field["cny_check"]["raw"] == words
    assert field["normalized"] == (None if conflict else "39581." + cents)
    assert field["raw"] == last[1:-5]
    assert "CNY_WORDS_ONLY" not in field["reasons"]
    assert gross_sample(rows).words == words
    assert price_reading(rows)["status"] == status


@pytest.mark.parametrize("heading", ["合同总价", "合同金额", "合同价款", "合同价格"])
@pytest.mark.parametrize("layout", ["words", "wrapped", "conflict"])
def test_tax_suffix_on_longest_heading(heading, layout):
    title = heading + "（含税）：人民币（大写）柒万贰仟零捌元陆角整"
    lines = [title]
    if layout != "words":
        lines.append("（￥72,008." + ("65" if layout == "conflict" else "60") + "）")
    f = fields(*lines)["amount"]
    if layout == "words":
        assert f["normalized"] == "72008.60" and "CNY_WORDS_ONLY" in f["reasons"]
    elif heading == "合同价格":
        # A generic service heading needs the explicit closing tax label for a paired price.
        assert f["normalized"] is None
    else:
        assert f["cny_check"]["status"] == ("match" if layout == "wrapped" else "mismatch")
        assert f["normalized"] == ("72008.60" if layout == "wrapped" else None)
        assert "CNY_WORDS_ONLY" not in f["reasons"]
