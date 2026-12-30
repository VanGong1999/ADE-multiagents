"""A contract summary row must keep each value in its own column."""

import pytest
from tests.unit.extraction_helpers import Builder, Table, page_artifacts
from tests.unit.test_contract_names import ENV, SCHEMA, fields

from omniocr.extraction.engine import ExtractionEngine
from omniocr.extraction.grounding import GroundingContext, ground
from omniocr.extraction.parse import Proposal
from omniocr.extraction.providers import RulesProvider

HEAD = ["合同编号", "甲方", "乙方", "签订日期", "合同金额", "签字人"]
ROW = ["HT-2026-232", "青山有限公司", "山海有限公司", "2026年5月16日", "15600.00元", "张明"]
PATHS = ["contract_no", "party_a", "party_b", "sign_date", "amount", "signer"]


@pytest.mark.parametrize("n", range(6))
def test_form_permutations_cite_the_data_row(n):
    got = fields(Table([HEAD[n:] + HEAD[:n], ROW[n:] + ROW[:n]]))
    for i, path in enumerate(PATHS):
        field = got[path]
        assert field["raw"] == ROW[i] and field["normalized"]
        assert field["evidence"][0]["atom_id"] == f"p0-t0-r1c{(i - n) % 6}-l0"
        assert field["provenance"]["label"] == HEAD[i]
    assert got["amount"]["disposition"] == got["contract_no"]["disposition"] == "needs_review"


@pytest.mark.parametrize(
    "rows",
    [
        [HEAD, ROW, ROW],
        [["原合同编号", "甲方"], ROW[:2]],
        [["合同编号", "甲方", "金额"], [ROW[0], ROW[1], ROW[4]]],
        [["合同编号", "甲方", "合同编号"], [ROW[0], ROW[1], "X-123"]],
    ],
)
def test_lists_prior_references_ambiguous_amounts_and_duplicate_keys_are_not_summary_forms(rows):
    assert all(not f["raw"] for f in fields(Table(rows)).values())


@pytest.mark.parametrize(
    "problem", ["overlap", "irregular", "straddling_lines", "grid_agreement", "multirow"]
)
def test_bad_grid_neither_proposes_nor_supports_model_code(problem):
    rev = Builder([[Table([HEAD, ROW] + ([ROW] if problem == "multirow" else []))]]).build()
    atoms = rev.atom_index()
    if problem == "overlap":
        atoms["p0-t0-r1c0"].attributes["col_span"] = 2
    elif problem != "multirow":
        atoms["p0-t0"].attributes[problem] = problem != "grid_agreement"
    out = ExtractionEngine(SCHEMA, [RulesProvider()]).run(rev, page_artifacts(rev), ENV)
    assert all(not f["raw"] for f in out.fields)
    ctx = GroundingContext.build(rev, page_artifacts(rev), SCHEMA)
    proposal = Proposal("model", 0, "contract_no", "contract_no", None, ROW[0], ("p0-t0-r1c0",), None)
    assert not ground(proposal, SCHEMA.by_path()["contract_no"], ctx).supported


def test_invalid_signature_and_date_are_not_inferred():
    got = fields(Table([HEAD, ROW[:3] + ["2026年 月 日", "10000元至20000元", "请在此签名"]]))
    assert got["contract_no"]["raw"] == ROW[0]
    assert all(got[k]["normalized"] is None for k in ("amount", "sign_date", "signer"))


@pytest.mark.parametrize(
    "text,shift,same,usable",
    [
        ("AB", 0, False, True),
        ("AB", 80, False, False),
        ("AB", 0, True, False),
        ("甲方", 0, False, False),
        ("2026", 0, False, False),
    ],
)
def test_overlapping_header_requires_separate_spatially_matching_evidence(text, shift, same, usable):
    from tests.unit.extraction_helpers import box

    rev = Builder([[Table([HEAD, ROW])]]).build()
    header = rev.atom_index()["p0-t0-r0c2-l0"]
    header.candidate_ids.append("candidate-whole")
    rev.pages[0].atoms[rev.pages[0].atoms.index(header)] = header.model_copy(
        update={"polygon": box(10, 10, 110, 60)}
    )
    part = header.model_copy(
        update={
            "atom_id": "fragment",
            "candidate_ids": ["candidate-whole" if same else "candidate-split"],
            "reading_order": 1,
            "text": text,
            "attributes": {"split_from": "larger", "split_by": "word_boxes"},
            "polygon": box(20 + shift, 15, 100 + shift, 55),
            "text_span": None,
        }
    )
    rev.pages[0].atoms.append(part)
    out = ExtractionEngine(SCHEMA, [RulesProvider()]).run(rev, page_artifacts(rev), ENV)
    got = next(f for f in out.fields if f["path"] == "party_b")
    if usable:
        assert got["normalized"] == ROW[2]
        assert "CONTRACT_HEADER_CONFLICT" in got["reasons"] and got["disposition"] == "needs_review"
        assert got["provenance"]["label"] == "乙方"
    else:
        assert got["normalized"] is None


@pytest.mark.parametrize("offset", range(6))
@pytest.mark.parametrize("pairs", [1, 2])
def test_contract_side_labels_cite_only_their_right_neighbor(offset, pairs):
    rows = []
    for j in range(0, 6, pairs):
        row = []
        for col in range(pairs):
            i = (j + offset + col) % 6
            row.extend([HEAD[i] + "：", ROW[i]])
        rows.append(row)
    got = fields(Table(rows))
    for i, path in enumerate(PATHS):
        r, c = divmod((i - offset) % 6, pairs)
        item = got[path]
        assert item["normalized"] and item["raw"] == ROW[i]
        assert item["provenance"]["label"] == HEAD[i]
        assert item["evidence"][0]["atom_id"] == f"p0-t0-r{r}c{2 * c + 1}-l0"


def test_two_row_side_form_never_uses_the_label_as_a_value():
    got = fields(Table([["甲方", "青山有限公司"], ["乙方", "山海有限公司"]]))
    assert got["party_a"]["raw"] == "青山有限公司" and got["party_b"]["raw"] == "山海有限公司"
    assert not got["party_a"]["alternatives"]


@pytest.mark.parametrize(
    "problem", ["repeat", "unknown", "hole", "previous", "conflict", "partial", "different_grid"]
)
def test_side_form_requires_a_complete_single_record_for_models_and_rules(problem):
    rows = [[h, v] for h, v in zip(HEAD, ROW, strict=True)]
    if problem == "repeat":
        rows[-1] = ["合同号", "OTHER-002"]
    if problem == "unknown":
        rows[-1] = ["订单号", "P-12"]
    if problem == "hole":
        rows[-1].pop()
    if problem == "previous":
        rows[-1] = ["原合同号", "OLD-001"]
    if problem == "partial":
        rows[-1][1] = ""
    rev = Builder([[Table(rows)]]).build()
    atoms = rev.atom_index()
    if problem == "conflict":
        atoms["p0-t0-r2c0"].attributes["content"] = "conflict"
    if problem == "different_grid":
        atoms["p0-t0-r3c1"].attributes["col_span"] = 2
    ctx = GroundingContext.build(rev, page_artifacts(rev), SCHEMA)
    prop = Proposal("model", 0, "contract_no", "contract_no", None, ROW[0], ("p0-t0-r0c1",), None)
    assert not ground(prop, SCHEMA.by_path()["contract_no"], ctx).supported
    out = ExtractionEngine(SCHEMA, [RulesProvider()]).run(rev, page_artifacts(rev), ENV)
    assert all(not f["raw"] for f in out.fields)


def test_side_form_rejects_cross_row_name_and_clipped_model_code():
    rev = Builder([[Table([[h, v] for h, v in zip(HEAD, ROW, strict=True)])]]).build()
    ctx = GroundingContext.build(rev, page_artifacts(rev), SCHEMA)
    for path, row, raw, valid in [
        ("party_a", 2, ROW[2], False),
        ("party_b", 2, ROW[2], True),
        ("contract_no", 0, "2026", False),
    ]:
        prop = Proposal("model", 0, path, path, None, raw, (f"p0-t0-r{row}c1",), None)
        assert ground(prop, SCHEMA.by_path()[path], ctx).supported is valid


def test_side_summary_cannot_borrow_an_omitted_row_from_another_chunk():
    import json

    from omniocr.extraction.context import Chunk, units_of

    rev = Builder([[Table([[h, v] for h, v in zip(HEAD, ROW, strict=True)])]]).build()
    units = units_of(rev)
    partial = Chunk(0, units[:-2])
    assert len(partial.units) == 10
    reply = RulesProvider().propose(partial, SCHEMA, ENV)
    assert reply.raw and json.loads(reply.raw)["fields"] == []


@pytest.mark.parametrize("paired", [True, False])
def test_metadata_is_not_a_field_or_a_source_for_a_proposal(paired):
    rows = [[key, value] for key, value in zip(HEAD, ROW, strict=True)]
    rows.insert(1, ["项目名称", "山海有限公司"])
    rows.insert(5, ["签订地点：", "上海市"])
    if paired:
        rows = [rows[i] + rows[i + 1] for i in range(0, 8, 2)]
    got = fields(Table(rows))
    assert [got[p]["raw"] for p in PATHS] == ROW
    rev = Builder([[Table(rows)]]).build()
    ctx = GroundingContext.build(rev, page_artifacts(rev), SCHEMA)
    atom = "p0-t0-r0c3" if paired else "p0-t0-r1c1"
    prop = Proposal("model", 0, "party_b", "party_b", None, ROW[2], (atom,), None)
    assert not ground(prop, SCHEMA.by_path()["party_b"], ctx).supported


@pytest.mark.parametrize(
    "extra",
    [
        [["项目名称", "甲方"]],
        [["签订地点", "项目名称："]],
        [["项目名称", "办公用品"], ["项目名称：", "汽车"]],
        [["项目名称", "采购"], ["原合同编号", "HT-123"]],
        [["项目名称", "采购"], ["合同编号", "HT-123"]],
        [["原项目名称", "办公用品"]],
    ],
)
def test_metadata_never_enables_multiple_records_or_disguised_headers(extra):
    rows = [[key, value] for key, value in zip(HEAD, ROW, strict=True)]
    assert all(not f["raw"] for f in fields(Table(rows + extra)).values())


def test_metadata_does_not_count_toward_minimum_fields():
    rows = [["合同编号", ROW[0]], ["项目名称", "采购"], ["签订地点", "上海市"]]
    assert all(not f["raw"] for f in fields(Table(rows)).values())
    rev = Builder([[Table(rows)]]).build()
    ctx = GroundingContext.build(rev, page_artifacts(rev), SCHEMA)
    assert not ctx.contract_forms
