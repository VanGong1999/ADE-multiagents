"""Keep signing attribution and literal offsets despite OCR row joins."""

import pytest
from tests.unit.extraction_helpers import Builder, Table, page_artifacts
from tests.unit.test_contract_names import SCHEMA, fields

from omniocr.extraction.grounding import GroundingContext, ground
from omniocr.extraction.parse import Proposal
from omniocr.repair.mobile_band import date_options


@pytest.mark.parametrize("cell", [True, False])
@pytest.mark.parametrize(
    "heading,tail,who",
    [
        ("签订日期（甲方）：", "", "甲方"),
        ("签 约 时间 (乙 方): ", "", "乙方"),
        ("采购人：签署日期：", "", "采购人"),
        ("委托方（盖章）签署时间：", "", "委托方"),
        ("签署日期：", "（丙方）", "丙方"),
        ("签署日期：", " (承包方)。", "承包方"),
        ("签订时间（供应商）：", "", "供应商"),
        ("甲方(签章):签订时间:", "", "甲方"),
    ],
)
def test_explicit_party_tag(heading, tail, who, cell):
    raw = "2032年3月8日"
    line = heading + raw + tail
    fs = fields(Table([[line]]) if cell else line)
    f = fs["sign_date"]
    assert f["normalized"] == "2032-03-08" and f["raw"] == raw
    assert f["reasons"] == ["DATE_SIGNATORY_ONLY"] and f["disposition"] == "needs_review"
    assert fs["party_a"]["normalized"] is None and fs["party_b"]["normalized"] is None
    assert line[slice(*f["evidence"][0]["text_span"])] == raw
    (row,) = date_options([line])
    assert row["label"].startswith(who) and row["normalized"] == f["normalized"]


@pytest.mark.parametrize(
    "prefix",
    [
        "原销售合同",
        "被替代的施工协议",
        "引用框架合同的",
        "上次租赁合同甲方（盖章）",
        "计划的供货合同",
        "旧销售合同乙方：",
    ],
)
def test_prior_not_reused(prefix):
    prior = prefix + "签署日期：2022年9月16日"
    active = "本合同签订时间：2032年9月29日"
    for line in (prior + "，" + active, active + "," + prior):
        f = fields(line)["sign_date"]
        assert f["normalized"] == "2032-09-29" and not f["alternatives"]
        assert [r["normalized"] for r in date_options([line])] == ["2032-09-29"]
        rev = Builder([[line]]).build()
        ctx = GroundingContext.build(rev, page_artifacts(rev), SCHEMA)
        p = Proposal("model", 0, "sign_date", "sign_date", None, "2022-09-16", ("p0-l0",), None)
        assert not ground(p, SCHEMA.by_path()["sign_date"], ctx).supported


@pytest.mark.parametrize("sep", ["，", ",", "；", " ", ""])
@pytest.mark.parametrize("side", ["乙方签约日期", "签订日期（乙方）", "供方（盖章）签署日期"])
def test_countersign_and_document(sep, side):
    line = f"合同签约日期：2034年1月1日{sep}{side}：2034年1月4日"
    f = fields(line)["sign_date"]
    assert f["normalized"] == "2034-01-01" and f["reasons"] == ["FIELD_CONFLICT"]
    (alt,) = f["alternatives"]
    assert alt["party_only"] and alt["value"] == "2034-01-04"
    assert line[slice(*alt["citation"]["text_span"])] == "2034年1月4日"
    assert [r["normalized"] for r in date_options([line])] == ["2034-01-01", "2034-01-04"]


@pytest.mark.parametrize("label", ["合同编号", "合同号码", "本合同编码", "Contract No"])
def test_number_after_date(label):
    f = fields(f"签约时间：2034/6/23，{label}：CB-839")
    assert f["sign_date"]["normalized"] == "2034-06-23"
    assert f["contract_no"]["normalized"] == "CB-839"


@pytest.mark.parametrize(
    "tail",
    ["，至2031年4月5日", "，验收时间：2031年4月5日", "（计划）", "（甲方付款）", "，另行确认", "(乙方)待定"],
)
def test_unknown_continuation(tail):
    line = "签约时间：2030年10月21日" + tail
    assert fields(line)["sign_date"]["normalized"] is None
    assert not date_options([line])
