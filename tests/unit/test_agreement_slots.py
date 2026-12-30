"""Purchase agreements: close the role, amount and human review boundaries."""

import pytest
from tests.unit.extraction_helpers import Builder, page_artifacts
from tests.unit.test_contract_names import SCHEMA, fields

from omniocr.extraction.grounding import GroundingContext, ground
from omniocr.extraction.parse import Proposal


def _ground(line, path, value):
    rev = Builder([[line]]).build()
    ctx = GroundingContext.build(rev, page_artifacts(rev), SCHEMA)
    return ground(
        Proposal("model", 0, path, path, None, value, ("p0-l0",), None), SCHEMA.by_path()[path], ctx
    )


@pytest.mark.parametrize(
    "text",
    [
        "总经理",
        "待确认",
        "请签名",
        "详见附件",
        "张先生",
        "未填写",
        "代签",
        "李青有限公司",
        "张宁/陈明",
        "甲方公章",
        "签署日期为下月",
        "王扬（签字）",
        "××",
        "N/A",
        "张宁等",
        "经办人",
        "待补充",
        "部门主管",
        "签名处",
        "无",
        "法定代表人",
        "王*华",
        "李女士",
        "据实填写",
    ],
)
def test_legacy_signer_does_not_promote_a_title_or_instruction(text):
    line = "签字人：" + text
    assert fields(line)["signer"]["normalized"] is None
    assert not _ground(line, "signer", text).supported
    assert fields("签字人：", text)["signer"]["normalized"] is None


@pytest.mark.parametrize(
    ("label", "name"),
    [
        ("乙方授权代表（签字）", "唐青"),
        ("甲方代表(签名)", "王翔"),
        ("授权代理人（签字）", "欧阳正"),
        ("法定代表人（签字）", "应宸"),
        ("委托代理人（签名）", "叶晓宁"),
        ("签字人", "李宁"),
        ("签字人（乙方）", "Bob Li"),
        ("Signed by", "Alice Chen"),
        ("签字人", "阿依·古丽"),
    ],
)
def test_explicit_signature_role_is_not_proof_of_execution(label, name):
    text = f"{label}：{name}"
    f = fields(text)["signer"]
    assert f["normalized"] == name and f["provenance"]["label"] == label
    assert "CONTRACT_SIGNING_ROLE" in f["reasons"] and f["disposition"] == "needs_review"
    assert _ground(text, "signer", name).supported


@pytest.mark.parametrize(
    "label", ["授权代表", "法定代表人", "代表（盖章）", "项目负责人（签字）", "原授权代表（签字）"]
)
def test_representative_without_explicit_current_signing_label_is_not_the_signer(label):
    line = label + "：王江"
    assert fields(line)["signer"]["normalized"] is None
    assert not _ground(line, "signer", "王江").supported


def test_matching_and_competing_roles_survive_on_one_line():
    f = fields("甲方授权代表（签字）：王江 乙方代表（签字）：赵萌")["signer"]
    assert "FIELD_CONFLICT" in f["reasons"]
    assert {f["normalized"], f["alternatives"][0]["value"]} == {"王江", "赵萌"}
    assert f["alternatives"][0]["citation"]["text_span"] != f["evidence"][0]["text_span"]
    assert fields("授权代表（签字）：", "王江")["signer"]["normalized"] is None
    assert fields("签字人：", "邵明")["signer"]["normalized"] == "邵明"


@pytest.mark.parametrize(
    "lead", ["协议含税总价", "协议含税总金额", "协议总价（含税）", "协议总额(含税)", "协议总金额（含税）"]
)
def test_agreement_total_includes_exact_currency_and_tax_scope(lead):
    text = "3.2 本" + lead + "为人民币12,500.00元。"
    f = fields(text)["amount"]
    assert f["raw"] == "人民币12,500.00元" and f["normalized"] == "12500.00"
    assert f["disposition"] == "needs_review"
    assert _ground(text, "amount", f["raw"]).supported
    assert not _ground(text, "amount", "500.00").supported


@pytest.mark.parametrize(
    "line",
    [
        "协议总价（不含税）：12500元",
        "上期协议含税总价：12500元",
        "预计协议含税总价为12500元",
        "协议含税总价为12500元/年",
        "协议含税总价为12500元×3",
        "协议含税总价为12500美元",
        "协议含税总价为12500万元",
        "协议含税总价为12500元，另收100元",
        "协议含税总价为12500元，",
        "协议含税总价为12500元，其中不含税价11000元，税额10元。",
    ],
)
def test_partial_or_disqualified_agreement_does_not_become_total(line):
    assert fields(line)["amount"]["normalized"] is None


def test_agreement_tax_components_do_not_replace_the_gross_total():
    line = "协议总价：１２，５００元（含税），其中不含税价11000元，税额1500元。"
    f = fields(line)["amount"]
    assert f["normalized"] == "12500" and f["raw"] == "１２，５００元"
    assert not _ground(line, "amount", "11000元").supported
    assert not _ground(line, "amount", "1500元").supported


def _scan(pages, name, missing=()):
    from omniocr.review.clues import missing_field_clues

    rev = Builder(pages).build()
    return missing_field_clues(
        dict(
            document=rev.model_dump(mode="json"),
            page_artifacts={str(i): v for i, v in page_artifacts(rev).items() if i not in missing},
        ),
        name,
    )


def test_missing_totals_explain_actual_searchable_page_coverage():
    clues, scan = _scan(
        [["联系人：王江", "信息、价格、信息"], ["违约条款：金额另计"], ["125元"]], "amount", [2]
    )
    assert not clues
    assert scan == dict(pages=3, located_pages=2, signal_pages=0, limited=False)


@pytest.mark.parametrize(
    "text", ["按日支付 100 元", "每月支付１２，３００元", "赔付叁万元整", "首期支付2.5万元"]
)
def test_unlabelled_currency_is_only_a_search_anchor(text):
    clues, scan = _scan([["协议附表"], [text, "支付150元"]], "amount")
    assert scan["signal_pages"] == 1
    assert len(clues) == 1 and clues[0]["currency_hint"]
    assert clues[0]["context_atom"] == "p1-l0" and clues[0]["term"] in ("元", "万元")
    assert fields(text)["amount"]["normalized"] is None


def test_signing_search_distinguishes_clauses_from_slots_and_never_echoes_a_name():
    clues, scan = _scan(
        [["双方签字后生效"], ["甲方代表（签字）：唐青", "乙方授权代表（签字）："], ["盖章"]], "signer"
    )
    assert scan == dict(pages=3, located_pages=3, signal_pages=1, limited=False)
    assert "唐青" not in str((clues, scan))


def test_missing_amount_search_limits_and_discarded_source():
    clues, scan = _scan([["附" * 2100 + "130元"], ["234元件"], ["共98元素"]], "amount")
    assert not clues and scan["limited"] and scan["signal_pages"] == 0
    clues, scan = _scan([[f"按天支付{n}元"] for n in range(8)], "amount")
    assert len(clues) == 6 and scan["signal_pages"] == 8
    assert _scan([["姓名"]], "party_b") == ([], None)


@pytest.mark.parametrize("name", ["沈 宁", "沈　海 宁", "J. R. Bell", "Renée O’Shea", "Anne-Marie Rey"])
def test_original_spacing_and_latin_names_remain_grounded(name):
    f = fields("签字人：" + name)["signer"]
    assert f["raw"] == name and f["disposition"] == "needs_review"


@pytest.mark.parametrize(
    "name", ["待 确认", "授 权 代表", "部 门 主 管", "X", "Company Name", "Not signed", "Director"]
)
def test_spaced_instructions_and_english_placeholders_are_not_names(name):
    assert fields("签字人：" + name)["signer"]["normalized"] is None
