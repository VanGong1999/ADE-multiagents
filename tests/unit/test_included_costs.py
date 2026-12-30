"""Total before a list of covered costs, never a price inferred from that list."""

from copy import deepcopy

import pytest
from tests.unit.test_contract_names import SCHEMA, fields
from tests.unit.test_printed_contract_forms import price

from omniocr.extraction.contract_price import included_cost_pair
from omniocr.extraction.grounding import GroundingContext, ground
from omniocr.extraction.parse import Proposal
from omniocr.extraction.synthetic import Builder, page_artifacts
from omniocr.pipeline.runner import Runner, StageFailure
from omniocr.review.handoff import _cost_scope_hold

HEAD = "5.4.1 本合同价格为人民币（大写）玖万叁仟贰佰壹拾元陆角捌分"
NUMBER = "￥93,210.68"
CLOSE = "（" + NUMBER + "）（含税）"
SCOPE = "，本合同价格包括"


@pytest.mark.parametrize("layout", ["one", "two", "bracket"])
@pytest.mark.parametrize(
    "note,next_line",
    [
        ("设备、运输及调试费用。", None),
        ("甲方委托乙方完成", "项目所需的全部费用。"),
        ("人工、材料、", "安装及检测费用。"),
    ],
)
@pytest.mark.parametrize("currency", ["￥", "¥"])
def test_declared_spans(layout, note, next_line, currency):
    tail = CLOSE.replace("￥", currency) + SCOPE + note
    lines = [HEAD + tail] if layout == "one" else [HEAD, tail] if layout == "two" else [HEAD + "（", tail[1:]]
    if next_line:
        lines.append(next_line)
    rev, ctx, f = price(lines)
    assert f["raw"] == currency + NUMBER[1:] and f["normalized"] == "93210.68"
    assert f["disposition"] == "needs_review" and "CNY_COST_SCOPE" in f["reasons"]
    assert rev.text[slice(*f["evidence"][0]["text_span"])] == f["raw"]
    check = f["cny_check"]
    assert (
        check["status"] == "match"
        and rev.text[slice(*check["citation"]["text_span"])] == HEAD.split("）")[-1]
    )
    assert Runner._field_reviews(rev, [f], ctx, set())
    lost = deepcopy(f)
    lost["reasons"].remove("CNY_COST_SCOPE")
    with pytest.raises(StageFailure):
        Runner._field_reviews(rev, [lost], ctx, set())


@pytest.mark.parametrize(
    "note",
    [
        "含税金额",
        "首期支付",
        "人民币叁万元",
        "暂定施工费",
        "另加运费",
        "包装费，材料费不含在内",
        "服务费不包括实施费",
        "安装费另计",
        "部分费用，结算为准",
        "每月服务",
        "尾款",
        "折扣",
        "运费，不计安装",
        "材料费用，不包括运输",
        "单价",
        "保证金",
        "美元",
        "人工费，不含税",
        "额外价款",
        "安装费。另付",
        "设备费￥356.00",
        "本次交付费用，税另计",
        "退还定金",
        "设备费、上限五万元",
        "运输费用，实际以验收为准",
        "设施" * 41,
        "、",
        "",
    ],
)
def test_do_not_extract_qualified_amount(note):
    tail = CLOSE + SCOPE + note
    assert included_cost_pair(HEAD + tail) is None
    assert fields(HEAD, tail)["amount"]["normalized"] is None


@pytest.mark.parametrize(
    "extra",
    [
        [],
        ["须另付的差旅费。"],
        ["包含运输费，但不含设备费。"],
        ["余款按每月结算。"],
        ["追加金额￥200.00"],
        ["实际以交付为准。"],
    ],
)
def test_continuation_veto(extra):
    rev, ctx, f = price([HEAD, CLOSE + SCOPE + "合同履行期间", *extra])
    assert f["normalized"] is None and "AMOUNT_CLAUSE_CONTINUES" in f["reasons"]
    f["normalized"] = "93210.68"
    with pytest.raises(StageFailure):
        Runner._field_reviews(rev, [f], ctx, set())


@pytest.mark.parametrize("value", ["93,210.68", "93", "￥93", "210.68", "￥93,210.6"])
def test_model_cannot_clip_total(value):
    rev = Builder([[HEAD, CLOSE + SCOPE + "装卸费。"]]).build()
    line = [a for a in rev.pages[0].atoms if a.kind == "line"][-1]
    proposal = Proposal("model", 0, "amount", "amount", None, value, (line.atom_id,), None)
    assert not ground(
        proposal, SCHEMA.by_path()["amount"], GroundingContext.build(rev, page_artifacts(rev), SCHEMA)
    ).supported


@pytest.mark.parametrize(
    "bad",
    [
        "￥93.210.68",
        "￥93,210.6",
        "￥93,210.680",
        "￥93,2 10.68",
        "Y93,210.68",
        "93,210.68",
        "￥93,210",
        "$93,210.68",
        "￥93，21.68",
        "￥93,210.67",
    ],
)
def test_no_guessed_digits(bad):
    f = fields(HEAD, CLOSE.replace(NUMBER, bad) + SCOPE + "安装费。")["amount"]
    assert f["normalized"] is None
    if bad.endswith(".67"):
        assert f["cny_check"]["status"] == "mismatch" and "CNY_WORDS_MISMATCH" in f["reasons"]


@pytest.mark.parametrize(
    "problem",
    [
        "missing",
        "other_anchor",
        "other_page",
        "other_eng",
        "invalid",
        "wrong",
        "different",
        "uncertain",
        "words",
        "prefix",
        "tax",
        "multiple",
    ],
)
def test_conflicting_regional_check_cannot_authorize_accept(problem):
    f = fields(HEAD, CLOSE + SCOPE + "运输费。")["amount"]
    anchor = f["cny_check"]["citation"]["atom_id"]
    regions = [dict(atom_id=anchor, page_index=0)]
    bundle = dict(repair=dict(price_bands=regions))
    band = dict(engine="E10", status="match", role="gross", computed="93210.68")
    hits = [dict(atom_id=anchor, price_band=band)]
    assert not _cost_scope_hold(f, bundle, hits)
    if problem == "missing":
        hits.clear()
    if problem == "other_anchor":
        regions[0]["atom_id"] = "other"
    if problem == "other_page":
        regions[0]["page_index"] = 7
    if problem == "other_eng":
        band["engine"] = "E09"
    if problem == "invalid":
        band["status"] = "unpaired"
    if problem == "wrong":
        band["computed"] = "93210.69"
    if problem == "different":
        band["comparison_rows"] = dict(status="different")
    if problem == "uncertain":
        band["comparison_rows"] = dict(readings=[{"marker_unclear": True}])
    if problem == "words":
        band["first_read"] = dict(words_status="mismatch")
    if problem == "prefix":
        band["first_read"] = dict(uncertain_marker=True)
    if problem == "tax":
        band["tax_status"] = "mismatch"
    if problem == "multiple":
        regions.append(regions[0])
    assert _cost_scope_hold(f, bundle, hits)


@pytest.mark.parametrize(
    "edge",
    [
        "。但美元另计",
        "（暂估）",
        "；每期扣除",
        "_",
        " 。补差",
        "￥３.００",
        "%",
        "、按日浮动",
        "，可变部分",
        "费用调整",
        "，超出部分",
        "变更价款",
        "，追加费用",
        "，并追加尾款",
        "，人工费不在本合同范围内",
        "，补价条款",
    ],
)
def test_entire_suffix_is_required(edge):
    tail = CLOSE + SCOPE + "软件设计、维护费" + edge
    assert not included_cost_pair(HEAD + tail)
    assert fields(HEAD, tail)["amount"]["normalized"] is None


@pytest.mark.parametrize(
    "tail",
    [
        "本合同价格包括甲方委托的咨询服务费。",
        "该合同价格包括设备运输及现场安装费用。",
        "该合同价格包括人工费、材料费。",
    ],
)
def test_whole_tail_review_and_adjacent_reference(tail):
    text = CLOSE + "，" + tail
    rev, ctx, f = price([HEAD, text, "6.3 履行安排"])
    assert f["normalized"] == "93210.68" and f["cny_check"]["status"] == "match"
    assert "CNY_COST_SCOPE" in f["reasons"] and Runner._field_reviews(rev, [f], ctx, set())
