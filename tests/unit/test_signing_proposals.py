"""Model proposals must cite the actual signing slot, even if the calendar date is real."""

import pytest
from tests.unit.extraction_helpers import Builder, page_artifacts
from tests.unit.test_contract_names import SCHEMA

from omniocr.extraction.grounding import GroundingContext, ground
from omniocr.extraction.parse import Proposal


@pytest.mark.parametrize(
    "key,tail",
    [
        ("签署日期：", "（暂定）"),
        ("签署时间（计划）：", ""),
        ("签订日期：", "至2041年10月10日"),
        ("签约日期：2034年5月2日 交付日期：", ""),
        ("签署日期：拟于", ""),
        ("签署日期：预计 ", ""),
        ("签署日期：", "到2043年10月1日"),
        ("签署日期：", "（签章）待确认"),
        ("签约时间：", "，待定"),
        ("签署日期：", "之后生效"),
        ("签署日期（甲方）：", "（预计）"),
        ("本合同签署日期：", "～2043年2月10日"),
    ],
)
def test_model_may_not_strip_qualifier(key, tail):
    line = key + "2040年3月26日" + tail
    rev = Builder([[line]]).build()
    ctx = GroundingContext.build(rev, page_artifacts(rev), SCHEMA)
    prop = Proposal("deepseek", 0, "sign_date", "sign_date", None, "2040-03-26", ("p0-l0",), None)
    assert not ground(prop, SCHEMA.by_path()["sign_date"], ctx).supported


@pytest.mark.parametrize(
    "key,tail,party",
    [
        ("签署日期：", "（盖章）。", False),
        ("签订日期（年/月/日）：", "", False),
        ("签约时间（乙方）：", "", True),
        ("签约日期【甲方】：", "", True),
        ("签订日期：", "（供方）", True),
        ("甲方（盖章）：签署日期为", "", True),
        ("本合同签约日期：", "，签订地点：南京", False),
        ("签署日期：", "，乙方签订时间：2041年4月7日", False),
        ("签约日期：", "（需方）签订日期：2041年4月7日", True),
    ],
)
def test_same_day_keeps_source_signature(key, tail, party):
    line = key + "2040年4月8日" + tail
    rev = Builder([[line]]).build()
    ctx = GroundingContext.build(rev, page_artifacts(rev), SCHEMA)
    prop = Proposal("deepseek", 0, "sign_date", "sign_date", None, "2040-04-08", ("p0-l0",), None)
    g = ground(prop, SCHEMA.by_path()["sign_date"], ctx)
    assert g.supported and g.raw == "2040年4月8日"
    assert ("DATE_SIGNATORY_ONLY" in g.reasons) == party


@pytest.mark.parametrize(
    "header,cell,ok,party",
    [
        ("签订日期（甲方）", "2031年12月30日", True, True),
        ("供应商签订日期", "2031年12月30日", True, True),
        ("签署日期", "2031年12月30日（供方）", True, True),
        ("本合同签署时间", "2031年12月30日", True, False),
        ("签署日期（拟）", "2031年12月30日", False, False),
        ("签订日期", "不晚于2031年12月30日", False, False),
        ("签订日期", "2031年12月30日（待确认）", False, False),
        ("原采购合同签署日期", "2031年12月30日", False, False),
    ],
)
def test_header_and_cell_both_constrain_date(header, cell, ok, party):
    from tests.unit.extraction_helpers import Table

    rev = Builder([[Table([[header], [cell]])]]).build()
    ctx = GroundingContext.build(rev, page_artifacts(rev), SCHEMA)
    prop = Proposal("model", 0, "sign_date", "sign_date", None, "2031-12-30", ("p0-t0-r1c0",), None)
    result = ground(prop, SCHEMA.by_path()["sign_date"], ctx)
    assert result.supported == ok
    assert ("DATE_SIGNATORY_ONLY" in result.reasons) == party


@pytest.mark.parametrize("sep", [" ", "，", "；"])
def test_disjoint_stamped_slots(sep):
    from tests.unit.test_contract_names import fields

    f = fields("本合同签约时间：2031年8月3日（签字）" + sep + "甲方签约日期：2031年7月29日")["sign_date"]
    assert f["normalized"] == "2031-08-03" and f["alternatives"][0]["party_only"]
