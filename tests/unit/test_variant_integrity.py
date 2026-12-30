"""Evidence copied to an ADE handoff may never change its role or its literal."""

import pytest
from tests.unit.extraction_helpers import Builder, page_artifacts
from tests.unit.test_contract_names import ENV, SCHEMA

from omniocr.extraction.engine import ExtractionEngine
from omniocr.extraction.providers import RulesProvider
from omniocr.grounding.verify import PageArtifact, VerificationContext
from omniocr.pipeline.runner import Runner, StageFailure


@pytest.mark.parametrize(
    "field,change",
    [
        ("amount", "valid"),
        ("amount", "omit"),
        ("amount", "spell"),
        ("amount", "reason"),
        ("amount", "value"),
        ("sign_date", "valid"),
        ("sign_date", "reason"),
        ("sign_date", "label"),
        ("sign_date", "party"),
        ("sign_date", "value"),
    ],
)
def test_rebuild_at_cited_location(field, change):
    rev = Builder(
        [["合同价格为人民币（大写）柒万陆千", "伍佰元整（￥76500.00元）（含税）", "乙方签约日期：203409.18"]]
    ).build()
    art = page_artifacts(rev)
    ctx = VerificationContext("a", "a", rev, {0: PageArtifact(art[0], rev.pages[0].render_sha256)}, {})
    result = ExtractionEngine(SCHEMA, [RulesProvider()]).run(rev, art, ENV)
    f = next(f for f in result.fields if f["name"] == field)
    reason = "CNY_VARIANT_WORDS" if field == "amount" else "DATE_SEPARATOR_MISSING"
    assert reason in f["reasons"]
    if change == "valid":
        assert reason in Runner._field_reviews(rev, [f], ctx, set())[0]["reasons"]
        return
    if change == "omit":
        del f["cny_check"]
    if change == "spell":
        f["cny_check"]["raw"] = "柒万陆仟"
    if change == "reason":
        f["reasons"].remove(reason)
    if change == "label":
        f["provenance"]["label"] = "签署日期"
    if change == "party":
        f["reasons"].remove("DATE_SIGNATORY_ONLY")
    if change == "value":
        f["normalized"] = "2034-09-19" if field == "sign_date" else "78500.00"
    with pytest.raises(StageFailure):
        Runner._field_reviews(rev, [f], ctx, set())
