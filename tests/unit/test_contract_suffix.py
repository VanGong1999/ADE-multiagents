"""Contract variants must not lose the suffix that distinguishes an amendment."""

import pytest
from tests.unit.extraction_helpers import Builder, page_artifacts
from tests.unit.test_contract_names import SCHEMA, fields

from omniocr.extraction.grounding import GroundingContext, ground
from omniocr.extraction.parse import Proposal


@pytest.mark.parametrize("code", ["EX2026-4052(A)", "EX2026-4052（B）"])
def test_suffix_kept_with_original_brackets(code):
    field = fields("合同编号：" + code)["contract_no"]
    assert field["raw"] == field["normalized"] == code
    assert field["disposition"] == "needs_review" and field["evidence"]


@pytest.mark.parametrize("tail", ["（A)", "(A）", "(A", "(ABC)", "(A)附录", "(A)2", "(A)(B)"])
def test_invalid_or_partial_suffix(tail):
    assert fields("合同编号：EX2026-4052" + tail)["contract_no"]["normalized"] is None


@pytest.mark.parametrize("tail", ["(A)", "（A）", "（A)", "(B"])
def test_model_must_not_strip_attached_variant(tail):
    rev = Builder([["合同编号：EX2026-4052" + tail]]).build()
    ctx = GroundingContext.build(rev, page_artifacts(rev), SCHEMA)
    proposal = Proposal("model", 0, "contract_no", "contract_no", None, "EX2026-4052", ("p0-l0",), None)
    assert not ground(proposal, SCHEMA.by_path()["contract_no"], ctx).supported


@pytest.mark.parametrize(
    "left,right",
    [("合同编号（甲方）", "合同编号(乙方)"), ("甲方合同编号", "乙方合同编号"), ("甲方合同号", "乙方合同号")],
)
def test_both_party_ids_are_cited_separately_without_inventing_signatories(left, right):
    items = fields(f"{left}：EX2025-036A", f"{right}：YX2025-036A")
    field = items["contract_no"]
    assert field["disposition"] == "needs_review" and "FIELD_CONFLICT" in field["reasons"]
    assert field["normalized"] == "EX2025-036A" and field["provenance"]["label"] == left
    assert any(a["raw"] == "YX2025-036A" and a["citation"] for a in field["alternatives"])
    assert items["party_a"]["raw"] is items["party_b"]["raw"] is None


def test_party_label_requires_the_current_line_and_original_revision():
    from copy import deepcopy

    from omniocr.review.contract_numbers import number_sources

    label = "合同编号（乙方）："
    value = "0000123"
    text = label + value
    box = [[0, 0], [100, 0], [100, 10], [0, 10]]
    ref = dict(
        document_id="d",
        revision=2,
        source_sha256="s",
        text_stream_id="t",
        page_index=0,
        artifact_id="img",
        atom_id="line",
        candidate_id="c",
        polygon=box,
        localization="native",
        text_span=[len(label), len(text)],
    )
    atom = dict(
        atom_id="line",
        kind="line",
        page_index=0,
        candidate_ids=["c"],
        text=text,
        text_span=[0, len(text)],
        polygon=box,
        localization="native",
    )
    doc = dict(
        document_id="d",
        revision=2,
        source_sha256="s",
        text_stream_id="t",
        text=text,
        pages=[dict(page_index=0, render_artifact_id="img", outcome="ok", atoms=[atom])],
    )
    data = dict(document=doc, page_artifacts={"0": "img"})
    field = dict(name="contract_no", raw=value, evidence=[ref])
    source = number_sources(data, field)
    assert source["line"]["party"] == "party_b"
    reviewed = dict(field, raw="different", evidence=[], review=dict(source_raw=value, source_evidence=[ref]))
    assert number_sources(data, reviewed) == source
    assert not number_sources(data, dict(field, name="party_b"))
    assert not number_sources(dict(data, page_artifacts={}), field)
    for change in (
        dict(revision=1),
        dict(candidate_id="other"),
        dict(text_span=[0, 3]),
        dict(artifact_id="other"),
    ):
        assert not number_sources(data, dict(field, evidence=[dict(ref, **change)]))
    for invalid in ("合同编号（甲方)：", "其他编号（乙方）：", "前文合同编号乙方："):
        assert len(invalid) == len(label)
        copy = deepcopy(data)
        copy["document"]["text"] = invalid + value
        copy["document"]["pages"][0]["atoms"][0]["text"] = invalid + value
        assert not number_sources(copy, field)
    atom["attributes"] = {"superseded_by": "later"}
    assert not number_sources(data, field)


@pytest.mark.parametrize(
    "label",
    [
        "原合同编号",
        "原采购合同编号",
        "主合同编号",
        "原协议（合同编号",
        "原合同的合同编号",
        "双方签订《供货合同》（合同编号",
        "Previous Contract No",
    ],
)
def test_referenced_number_is_not_this_contract(label):
    value = "OLD-2024"
    line = label + "：" + value
    assert fields(line)["contract_no"]["raw"] is None
    assert fields(line, "本合同编号：NEW-2025")["contract_no"]["normalized"] == "NEW-2025"
    for lines, atom in [([line], "p0-l0"), ([label + "：", value], "p0-l1")]:
        rev = Builder([lines]).build()
        ctx = GroundingContext.build(rev, page_artifacts(rev), SCHEMA)
        proposal = Proposal("model", 0, "contract_no", "contract_no", None, value, (atom,), None)
        assert not ground(proposal, SCHEMA.by_path()["contract_no"], ctx).supported


@pytest.mark.parametrize("label", ["业主合同编号", "《采购合同》合同编号", "本合同编号"])
def test_current_contract_number_with_heading(label):
    assert fields(label + "：EX-212")["contract_no"]["normalized"] == "EX-212"


@pytest.mark.parametrize(
    "label",
    [
        "变更前合同编号",
        "调整前甲方合同编号",
        "修改前的采购合同编号",
        "原合同号",
        "原协议编号",
        "旧合同号",
        "（修订前）合同号码",
        "作废合同号",
    ],
)
def test_superseded_number_cannot_outvote_current_one(label):
    from omniocr.extraction.contract_reference import number_warning

    old = label + "：HT-2023-003"
    current = "本合同号：HT-2026-231"
    assert number_warning(old) and not number_warning(current)
    row = fields(old, old, current)["contract_no"]
    assert row["normalized"] == "HT-2026-231" and "FIELD_CONFLICT" not in row["reasons"]
    assert len(row["evidence"]) == 1 and row["disposition"] == "needs_review"
    assert fields(old)["contract_no"]["raw"] is None


@pytest.mark.parametrize(
    "label", ["本协议编号", "合同号", "合同号码", "乙方合同号", "合同编号为", "Contract No."]
)
def test_exact_number_alias_and_span(label):
    line = label + "：HT-2026-231"
    row = fields(line)["contract_no"]
    assert row["normalized"] == "HT-2026-231" and row["disposition"] == "needs_review"
    assert line[slice(*row["evidence"][0]["text_span"])] == row["raw"]
    assert "FIELD_CONFLICT" not in row["reasons"]


@pytest.mark.parametrize(
    "label",
    [
        "",
        "发票号码：",
        "项目编号：",
        "合同号段：",
        "合同编号参见订单：",
        "合同编号作废，订单号：",
        "变更前合同号：",
    ],
)
def test_proposed_code_needs_a_contract_label(label):
    code = "HT-2024-001"
    rev = Builder([[label + code]]).build()
    ctx = GroundingContext.build(rev, page_artifacts(rev), SCHEMA)
    proposal = Proposal("model", 0, "contract_no", "contract_no", None, code, ("p0-l0",), None)
    assert not ground(proposal, SCHEMA.by_path()["contract_no"], ctx).supported


@pytest.mark.parametrize(
    "header,expected", [("合同号", True), ("变更前合同编号", False), ("合同号段", False), ("订单号", False)]
)
def test_number_proposed_in_table_requires_current_column(header, expected):
    from tests.unit.extraction_helpers import Table

    code = "HT-2026-231"
    rev = Builder([[Table([[header, "甲方"], [code, "青山有限公司"]])]]).build()
    ctx = GroundingContext.build(rev, page_artifacts(rev), SCHEMA)
    atom = next(a for a in rev.pages[0].atoms if a.text == code and a.kind == "line")
    proposal = Proposal("model", 0, "contract_no", "contract_no", None, code, (atom.atom_id,), None)
    assert ground(proposal, SCHEMA.by_path()["contract_no"], ctx).supported is expected
