"""Only a labelled eight-digit calendar day can supply a missing period."""

import pytest
from tests.unit.test_contract_names import fields

from omniocr.extraction.signing import COMPACT_DAY, compact_signing_day


@pytest.mark.parametrize("raw", ["204002.29", "2040.0229", "２０４００２．２９", "２０４０．０２２９"])
@pytest.mark.parametrize("label", ["签署日期", "签约时间", "签订日期"])
def test_spelling_is_distinct_from_iso_day(label, raw):
    day = fields(label + "：" + raw)["sign_date"]
    assert day["raw"] == raw and day["normalized"] == "2040-02-29"
    assert day["disposition"] == "needs_review" and COMPACT_DAY in day["reasons"]
    assert day["provenance"]["normalizer"] == "compact_signing_day_v1"
    assert day["provenance"]["input"] == raw and day["provenance"]["label"] == label


@pytest.mark.parametrize(
    "raw",
    [
        "204102.29",
        "2041.1131",
        "000002.02",
        "204109.7",
        "2041.121",
        "20411220",
        "204113.14",
        "2041.12170",
        "2041年1217",
        "20411O.04",
        "2041.0000",
        "2041-1112",
        "204109/17",
        "20419.017",
    ],
)
def test_no_missing_digits_or_impossible_dates(raw):
    assert compact_signing_day(raw) is None
    assert COMPACT_DAY not in fields("签约时间：" + raw)["sign_date"]["reasons"]


@pytest.mark.parametrize(
    "prefix", ["拟签订日期", "原合同签署日期", "上期签约时间", "生效日期", "申请时间", "合同编号"]
)
def test_other_roles_do_not_supply_a_signing_day(prefix):
    assert fields(prefix + "：204312.31")["sign_date"]["normalized"] is None


def test_prefer_intact_day_and_keep_the_disagreement():
    day = fields("签署日期：204308.19", "签约日期：2043年8月22日")["sign_date"]
    assert day["normalized"] == "2043-08-22" and COMPACT_DAY not in day["reasons"]
    assert day["alternatives"][0]["raw"] == "204308.19"
