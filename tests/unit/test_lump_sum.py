"""Tax-inclusive lump sums preserve the printed lines, even when one glyph is unreadable."""

import pytest
from tests.unit.extraction_helpers import Builder, page_artifacts
from tests.unit.test_contract_names import ENV, SCHEMA, fields

from omniocr.extraction.engine import ExtractionEngine
from omniocr.extraction.providers import RulesProvider
from omniocr.grounding.verify import PageArtifact, VerificationContext
from omniocr.pipeline.runner import Runner, StageFailure

HEAD = "本协议费用总额为包干价人民币_12300.00元（含税），（大写_壹万贰仟"
TAIL = "叁佰元整）。"


@pytest.mark.parametrize("lines", [(HEAD, TAIL), (HEAD + TAIL,)])
def test_lump_sum_with_separate_citations(lines):
    rev = Builder([list(lines)]).build()
    amount = fields(*lines)["amount"]
    assert amount["raw"] == "12300.00元" and amount["normalized"] == "12300.00"
    assert amount["disposition"] == "needs_review"
    check = amount["cny_check"]
    assert check["status"] == "match"
    assert rev.text[slice(*check["citation"]["text_span"])] == check["raw"]
    ctx = VerificationContext(
        "t", "t", rev, {k: PageArtifact(v, None) for k, v in page_artifacts(rev).items()}, {}
    )
    assert Runner._field_reviews(rev, [amount], ctx, set())
    if len(lines) == 2:
        assert rev.text[slice(*check["ending_citation"]["text_span"])] == check["ending_raw"] == "叁佰元整"
        for key, bad in (
            ("ending_raw", "元整"),
            ("ending_citation", check["citation"]),
            ("ending_citation", None),
        ):
            old = check.pop(key)
            if bad:
                check[key] = bad
            with pytest.raises(StageFailure):
                Runner._field_reviews(rev, [amount], ctx, set())
            check[key] = old
    else:
        assert check["raw"] == "壹万贰仟叁佰元整" and "ending_raw" not in check


@pytest.mark.parametrize(
    ("head", "tail", "status"),
    [
        (HEAD.replace("仟", "任"), TAIL, "unreadable"),
        (HEAD, TAIL.replace("元", "_元"), "unreadable"),
        (HEAD, TAIL.replace("元", "万元"), "unreadable"),
        (HEAD, TAIL.replace("叁", "肆"), "mismatch"),
    ],
)
def test_withhold_uncertain_amount(head, tail, status):
    amount = fields(head, tail + "如遇国家税率调整，本协议不含税金额保持不变，税率按最")["amount"]
    assert amount["raw"] == "12300.00元" and amount["normalized"] is None
    assert amount["cny_check"]["status"] == status
    assert amount["cny_check"]["ending_raw"] == tail[:-2]


@pytest.mark.parametrize(
    "lines",
    [
        (HEAD.replace("含税", "不含税"), TAIL),
        (HEAD.replace("费用", "预付款"), TAIL),
        (HEAD.replace("为", "暂定为"), TAIL),
        (HEAD[: HEAD.index("300")], HEAD[HEAD.index("300") :] + TAIL),
        (HEAD, TAIL + "另付税费。"),
        (HEAD, "备注", TAIL),
    ],
)
def test_reject_unqualified_lump_sum(lines):
    assert fields(*lines)["amount"]["raw"] is None


def test_cannot_join_across_pages():
    rev = Builder([[HEAD], [TAIL]]).build()
    out = ExtractionEngine(SCHEMA, [RulesProvider()]).run(rev, page_artifacts(rev), ENV)
    assert next(f for f in out.fields if f["path"] == "amount")["raw"] is None
