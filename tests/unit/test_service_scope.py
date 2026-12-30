"""A service description cannot turn an installment or an untaxed number into the gross price."""

import pytest
from tests.unit.extraction_helpers import Builder, box, page_artifacts
from tests.unit.test_contract_names import ENV, SCHEMA, fields

from omniocr.extraction.contract_price import service_capitals
from omniocr.extraction.engine import ExtractionEngine
from omniocr.extraction.providers import RulesProvider
from omniocr.fusion.align import Member, Region
from omniocr.fusion.arbitrate import arbitrate
from omniocr.grounding.verify import PageArtifact, VerificationContext
from omniocr.pipeline.runner import Runner, StageFailure
from omniocr.repair.price_band import explicit_total_cue

LEAD = "6.12 含税合同价格（设备维护服务费用）为人民币（大写）"
WORDS = "贰万捌仟柒佰叁拾玖元整"
NET = "6.13 不含税合同价格为人民币 26,400.00 元"
BAD = WORDS.replace("仟", "千").replace("拾", "十")


@pytest.mark.parametrize("service", ["维护", "设备检测", "技术", "咨询", "检修", ""])
@pytest.mark.parametrize("lead", ["", "8.2 ", "3.1.7、"])
def test_qualified_service_charge(lead, service):
    line = lead + "含税合同价格（" + service + "服务费用）为人民币（大写）" + WORDS
    assert explicit_total_cue(line)
    f = fields(line, NET)["amount"]
    assert f["normalized"] == "28739.00" and f["raw"] == WORDS
    assert f["disposition"] == "needs_review" and f["p_correct"] is None
    assert {"CNY_SERVICE_SCOPE", "CNY_WORDS_ONLY"} <= set(f["reasons"])
    assert f["provenance"]["normalizer"] == "cny_capitals_v1"


@pytest.mark.parametrize(
    "bad",
    ["不含税", "暂定含税", "计划含税", "预估含税", "旧含税", "税前", "首期含税", "含税总", "分项含税", ""],
)
def test_do_not_cut_an_unrelated_prefix(bad):
    text = LEAD.replace("含税", bad) + WORDS
    assert not service_capitals(text)
    assert not fields(text)["amount"]["normalized"]


@pytest.mark.parametrize(
    "risk",
    [
        "暂估",
        "非",
        "分期",
        "折扣",
        "年付",
        "每次",
        "单次",
        "上限",
        "首期",
        "预付",
        "另计",
        "扣除",
        "部分",
        "保证金",
        "税前",
        "违约",
        "预估",
        "美元",
        "拆分",
        "约定",
        "试验，含税",
        "折后",
    ],
)
def test_never_drop_the_scope_note(risk):
    row = LEAD.replace("设备维护", risk) + WORDS
    assert service_capitals(row) is None
    assert "CNY_SERVICE_SCOPE" not in fields(row)["amount"]["reasons"]


@pytest.mark.parametrize(
    "tail",
    [
        BAD,
        WORDS + "预付",
        WORDS + "（￥28,739.00）",
        WORDS + "另计",
        WORDS + "/年",
        WORDS + "至",
        WORDS.replace("元整", "元"),
    ],
)
def test_exact_end_required(tail):
    assert service_capitals(LEAD + tail) is None


@pytest.mark.parametrize("change", ["hold", "origin", "value", "citation"])
def test_hold_and_citation_survive_handoff(change):
    rev = Builder([[LEAD + WORDS, NET]]).build()
    art = page_artifacts(rev)
    context = VerificationContext("a", "a", rev, {0: PageArtifact(art[0], rev.pages[0].render_sha256)}, {})
    out = ExtractionEngine(SCHEMA, [RulesProvider()]).run(rev, art, ENV)
    f = next(f for f in out.fields if f["name"] == "amount")
    if change == "hold":
        f["reasons"].remove("CNY_SERVICE_SCOPE")
    if change == "origin":
        f["provenance"]["input"] = BAD
    if change == "value":
        f["normalized"] = "26400.00"
    if change == "citation":
        f["evidence"][0]["text_span"][0] += 1
    with pytest.raises(StageFailure):
        Runner._field_reviews(rev, [f], context, set())


@pytest.mark.parametrize(
    "case",
    [
        "safe",
        "reverse",
        "other_label",
        "other_total",
        "weak_iou",
        "shared",
        "unmapped",
        "currency",
        "truncated",
        "different_note",
    ],
)
def test_spatial_tie_uses_one_complete_candidate(case):
    a, b = LEAD + " ".join(BAD), LEAD + WORDS
    if case == "reverse":
        a, b = b, a
    if case == "other_label":
        a = "不" + a
    if case == "other_total":
        a = LEAD + WORDS.replace("贰", "壹")
    if case == "currency":
        a = LEAD + WORDS.replace("玖元", "美元")
    if case == "truncated":
        a = a[:-1]
    if case == "different_note":
        a = a.replace("维护", "检测")
    x = Member("first", "E09", "tesseract", a, box(40, 215, 820, 267), 0)
    y = Member(
        "other",
        "E10",
        "tesseract" if case == "shared" else "ppocrv5-mobile",
        b,
        None if case == "unmapped" else box(45, 223, 290 if case == "weak_iou" else 825, 270),
        1,
    )
    d = arbitrate(Region("r", [x, y], "spatial"), accept=lambda _: True)
    assert d.text == (b if case == "safe" else a)
    assert d.status == "needs_review" and d.support == 1
    assert {d.text, d.alternatives[0]["text"]} == {a, b}
