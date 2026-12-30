"""A changed total is distinct from the old price and individual instalments."""

import pytest
from tests.unit.test_contract_names import fields

LINE = "约定的合同总金额变更为人民币16700元（大写：壹万陆仟柒佰元整）。"


def test_explicit_amendment_is_a_cited_review_candidate():
    amount = fields(LINE, "甲方需支付金额为人民币1200元，分期支付。")["amount"]
    assert amount["raw"] == "16700元" and amount["normalized"] == "16700"
    assert amount["disposition"] == "needs_review"
    assert amount["cny_check"]["status"] == "match"
    assert amount["cny_check"]["raw"] == "壹万陆仟柒佰元整"


@pytest.mark.parametrize(
    "line",
    [
        LINE.replace("变更为", "拟变更为"),
        LINE.replace("总金额", "预付款金额"),
        LINE.replace("变更为", "变更前为"),
        LINE.replace("变更为", "变更为不含税"),
        "如有需要，" + LINE,
        LINE + "另付税费。",
        LINE.replace("16700", "1670"),
    ],
)
def test_do_not_assume_a_modified_or_inconsistent_total(line):
    assert fields(line)["amount"]["normalized"] is None


def test_old_fragment_cannot_hide_the_changed_total():
    old = "总金额为人民币15000元（大写：壹万伍仟元整）。双方签订协议"
    amount = fields(old, LINE)["amount"]
    assert amount["raw"] == "16700元" and amount["normalized"] == "16700"
    assert amount["provenance"]["label"] == "合同总金额变更为"
    assert amount["cny_check"]["status"] == "match"
    assert "FIELD_CONFLICT" in amount["reasons"] and amount["disposition"] == "needs_review"
    assert any("15000" in a["raw"] for a in amount["alternatives"])


HEAD = "3.1.1合同价格（咨询费用）为人民币（大写）壹拾贰万叁仟元"
TAIL = "整（￥123，000.00）（含税）。其中不含税价人民币（大写）壹拾壹万"


def test_split_integer_ending_is_verified_and_locatable():
    from tests.unit.extraction_helpers import Builder, page_artifacts

    from omniocr.grounding.verify import PageArtifact, VerificationContext
    from omniocr.pipeline.runner import Runner, StageFailure

    rev = Builder([[HEAD, TAIL]]).build()
    amount = fields(HEAD, TAIL)["amount"]
    assert amount["normalized"] == "123000.00" and amount["disposition"] == "needs_review"
    check = amount["cny_check"]
    assert check["status"] == "match" and check["raw"] == "壹拾贰万叁仟元"
    assert rev.text[slice(*check["ending_citation"]["text_span"])] == "整"
    ctx = VerificationContext(
        "t", "t", rev, {k: PageArtifact(v, None) for k, v in page_artifacts(rev).items()}, {}
    )
    assert Runner._field_reviews(rev, [amount], ctx, set())
    check["ending_citation"] = check["citation"]
    with pytest.raises(StageFailure):
        Runner._field_reviews(rev, [amount], ctx, set())


@pytest.mark.parametrize(
    "bad",
    [
        TAIL[1:],
        TAIL.replace("含税", "未税"),
        TAIL.replace("123", "234"),
        TAIL + "另加200元",
        TAIL.replace("整", "角"),
    ],
)
def test_split_price_rejects_missing_or_inconsistent_evidence(bad):
    assert fields(HEAD, bad)["amount"]["normalized"] is None
