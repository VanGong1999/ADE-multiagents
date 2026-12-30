"""Purchase contract names need an explicit role and a complete literal citation."""

from __future__ import annotations

from typing import Any

import pytest
from tests.unit.extraction_helpers import Builder, Table, page_artifacts

from omniocr.domain.ids import TenantScope
from omniocr.extraction.engine import ExtractionEngine
from omniocr.extraction.grounding import GroundingContext, ground
from omniocr.extraction.parse import Proposal
from omniocr.extraction.providers import ProposeEnv, RulesProvider
from omniocr.schema.compiler import compile_schema
from omniocr.schema.templates import TEMPLATES

ENV = ProposeEnv(TenantScope("ten_x", "ws_x", "pr_x", frozenset({"operator"})), lambda b: "art_ctx")
SCHEMA = compile_schema(TEMPLATES["purchase_contract"])


def fields(*items: str | Table) -> dict[str, dict[str, Any]]:
    rev = Builder([list(items)]).build()
    out = ExtractionEngine(SCHEMA, [RulesProvider()]).run(rev, page_artifacts(rev), ENV)
    for f in out.fields:
        for ref in f["evidence"]:
            assert rev.text[slice(*ref["text_span"])] == f["raw"]
    return {f["path"]: f for f in out.fields}


@pytest.mark.parametrize(
    ("line", "path", "label", "value"),
    [
        ("甲方Blue River Trading Co.", "party_a", "甲方", "Blue River Trading Co."),
        ("乙方Green City Ltd", "party_b", "乙方", "Green City Ltd"),
        ("甲方〈(采购方):青山（北京）有限公司", "party_a", "甲方〈(采购方)", "青山（北京）有限公司"),
        ("买方（甲方）：甲方科技有限公司", "party_a", "买方（甲方）", "甲方科技有限公司"),
        ("供方(乙方): 丙丙厂  电话:1234", "party_b", "供方(乙方)", "丙丙厂"),
        (
            "Party A (Buyer): Acme Ltd.  Party B (Seller): Apple Co.",
            "party_b",
            "Party B (Seller)",
            "Apple Co.",
        ),
        ("签字人（甲方）：唐宁”电话:888", "signer", "签字人（甲方）", "唐宁"),
        ("签字人: 王青  乙方名称:上海乙方物流公司", "party_b", "乙方名称", "上海乙方物流公司"),
        ("乙方：月升厂甲方：青山厂", "party_a", "甲方", "青山厂"),
        ("乙方：月升厂甲方：青山厂", "party_b", "乙方", "月升厂"),
    ],
)
def test_exact_slots(line: str, path: str, label: str, value: str) -> None:
    f = fields(line)[path]
    assert f["normalized"] == value and f["provenance"]["label"] == label


@pytest.mark.parametrize(
    "line",
    [
        "甲方联系人:刘宁",
        "甲方Blue",
        "甲方Contact Green City Ltd",
        "甲方Green City Ltd 电话:123",
        "乙方shall pay Green City Ltd",
        "签字人Green City Ltd",
        "乙方GreenCityLtd",
        "甲方Blue River Ltd 乙方Green City Ltd",
        "甲方（卖方）：夜星厂",
        "买方：夜星厂",
        "乙方应付款",
        "签字人电话：1234",
        "Party A shall pay",
        "Signed by: _____",
        "甲方代表：刘宁",
        "乙方（甲方）：夜星厂",
        "乙方：地址：红旗路",
        "签字人：（签章）",
    ],
)
def test_no_assignment(line: str) -> None:
    record = fields(line)
    for path in ("party_a", "party_b", "signer"):
        assert record[path]["normalized"] is None


@pytest.mark.parametrize(
    ("line", "path", "value"),
    [
        ("甲方Blue River Trading Co.", "party_a", "Blue River"),
        ("甲方联系人：王丽", "party_a", "王丽"),
        ("甲方：星辰科技有限公司", "party_a", "星辰"),
        ("乙方：星辰公司", "party_a", "星辰公司"),
        ("签字人（甲方）：刘宁", "party_a", "刘宁"),
        ("甲方：星辰公司 电话：1827", "party_a", "1827"),
        ("签字人电话：1827", "signer", "1827"),
        ("甲方应在收到货物后付款", "party_a", "收到货物"),
    ],
)
def test_reject_borrowed_model_substring(line: str, path: str, value: str) -> None:
    rev = Builder([[line]]).build()
    ctx = GroundingContext.build(rev, page_artifacts(rev), SCHEMA)
    result = ground(
        Proposal("model", 0, path, path, None, value, ("p0-l0",), None), SCHEMA.by_path()[path], ctx
    )
    assert not result.supported and "ROLE_MISMATCH:contract_name" in result.reasons


def test_stacked_cell_and_same_page_scope() -> None:
    got = fields("甲方（采购人）：", "元星公司", "乙方：", "联系人：王工", Table([["签字人：李平"]]))
    assert got["party_a"]["normalized"] == "元星公司"
    assert got["party_b"]["normalized"] is None
    assert got["signer"]["normalized"] == "李平"
    rev = Builder([["甲方："], ["新月公司"]]).build()
    out = ExtractionEngine(SCHEMA, [RulesProvider()]).run(rev, page_artifacts(rev), ENV)
    assert all(f["normalized"] is None for f in out.fields)


def test_two_signatures_remain_separate_for_review() -> None:
    f = fields("甲方签字人：王明", "乙方签字人：李娜")["signer"]
    assert f["disposition"] == "needs_review" and "FIELD_CONFLICT" in f["reasons"]
    assert {f["normalized"], f["alternatives"][0]["value"]} == {"王明", "李娜"}
    assert f["alternatives"][0]["citation"]["atom_id"] != f["evidence"][0]["atom_id"]


@pytest.mark.parametrize(("word", "flagged"), [(0, None), (1, "party_a"), (2, None), (3, "party_b")])
def test_weak_word_cannot_flag_an_adjacent_party_or_label(word: int, flagged: str | None) -> None:
    rev = Builder([["甲方： 青云公司    乙方： 云海公司"]]).build()
    words = [a for a in rev.pages[0].atoms if a.kind == "word"]
    words[word].attributes["weak_word_v1"] = True
    out = ExtractionEngine(SCHEMA, [RulesProvider()]).run(rev, page_artifacts(rev), ENV)
    parties = {f["path"]: f for f in out.fields if f["path"] in ("party_a", "party_b")}
    assert {k: f["raw"] for k, f in parties.items()} == {"party_a": "青云公司", "party_b": "云海公司"}
    for path, f in parties.items():
        assert ("LOW_SCORE_NAME" in f["reasons"]) == (path == flagged)


@pytest.mark.parametrize(
    ("line", "path", "name"),
    [
        ("委托方（甲方）：春山工程有限公司", "party_a", "春山工程有限公司"),
        ("乙方(服务提供方):华北研究院", "party_b", "华北研究院"),
        ("受托人〈(乙方):北河技术服务有限公司", "party_b", "北河技术服务有限公司"),
    ],
)
def test_service_contract_requires_literal_designation_and_review(line, path, name):
    result = fields(line)[path]
    assert result["raw"] == result["normalized"] == name
    assert result["disposition"] == "needs_review" and "CONTRACT_SERVICE_ROLE" in result["reasons"]
    assert line[slice(*result["evidence"][0]["text_span"])] == name


@pytest.mark.parametrize(
    "line",
    [
        "甲方（受托人）：晨光公司",
        "服务方：城北公司",
        "委托方（乙方）：晨光公司",
        "甲方（委托人）：采购部",
        "乙方（服务方）：应当提供服务",
        "受托方（乙方）：",
        "委托方（甲方）联系人：王明",
    ],
)
def test_no_service_party_by_inference(line):
    output = fields(line)
    assert all(output[k]["normalized"] is None for k in ("party_a", "party_b"))


@pytest.mark.parametrize(
    "tail", ["2025年6月12日", "年 月 日", "某某有限责任公司", "请在此处签字", "签字盖章后生效"]
)
def test_blank_signer_does_not_borrow_date_company_or_instruction(tail):
    assert fields("签字人：", tail)["signer"]["raw"] is None
    assert fields("签字人：" + tail)["signer"]["raw"] is None
    assert fields("签字人：", "欧阳晨")["signer"]["raw"] == "欧阳晨"
