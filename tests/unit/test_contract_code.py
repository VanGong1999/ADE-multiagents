"""Explicit Han-prefixed contract IDs and clipped model citations."""

from copy import deepcopy

import pytest
from tests.unit.extraction_helpers import Builder, page_artifacts
from tests.unit.test_contract_names import ENV, SCHEMA

from omniocr.extraction.engine import ExtractionEngine
from omniocr.extraction.grounding import GroundingContext, ground
from omniocr.extraction.normalize import normalize
from omniocr.extraction.parse import Proposal
from omniocr.extraction.providers import RulesProvider
from omniocr.schema.compiler import compile_schema
from omniocr.schema.templates import CONTRACT


def mixed_schema():
    draft = deepcopy(CONTRACT)
    code = draft["properties"]["contract_no"]
    del code["pattern"]
    code["x-omniocr"]["normalizer"] = "contract_code_v1"
    return compile_schema(draft)


@pytest.mark.parametrize("text", ["京采AB-002/3", "AB21", "沪A_1", "沪2026"])
def test_mixed_code_requires_review_and_full_literal(text):
    rev = Builder([["合同编号：" + text]]).build()
    out = ExtractionEngine(mixed_schema(), [RulesProvider()]).run(rev, page_artifacts(rev), ENV)
    field = next(f for f in out.fields if f["path"] == "contract_no")
    assert field["normalized"] == field["raw"] == text
    assert field["disposition"] == "needs_review"
    assert rev.text[slice(*field["evidence"][0]["text_span"])] == text
    if text[0].isascii() is False:
        assert normalize(text, SCHEMA.by_path()["contract_no"]).value is None


@pytest.mark.parametrize("text", ["合同待签", "京A B1", "京12号", "京AB①", "A/1-", "AB", "A1" * 33, "京A--2"])
def test_mixed_code_never_repairs_missing_or_ambiguous_characters(text):
    assert normalize(text, mixed_schema().by_path()["contract_no"]).value is None


@pytest.mark.parametrize("line", ["合同编号：京A12", "合同编号：A12尾", "合同编号：A12-"])
@pytest.mark.parametrize("schema", [SCHEMA, mixed_schema()])
def test_model_cannot_delete_code_prefix_or_suffix(line, schema):
    rev = Builder([[line]]).build()
    ctx = GroundingContext.build(rev, page_artifacts(rev), schema)
    proposal = Proposal("model", 0, "contract_no", "contract_no", None, "A12", ("p0-l0",), None)
    assert not ground(proposal, schema.by_path()["contract_no"], ctx).supported
