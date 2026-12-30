"""Never back-fill a spelling from a matching numeric total."""

import pytest
from tests.unit.test_contract_names import fields

from omniocr.extraction.cny import financial_amount
from omniocr.extraction.contract_price import VARIANT_WORDS, spanning_capitals

LEAD = "8.2 本合同价格（技术服务费用）为人民币（大写）"
WORDS = "贰万叁仟陆佰柒拾捌元玖角伍分"
END = "（￥23,678.95元）（含税）"
NET = "。其中不含税价格人民币（大写）贰万"


@pytest.mark.parametrize("cut", [3, 8, 12])
@pytest.mark.parametrize(
    "pair", ["贰貳", "万萬", "叁三", "仟千", "陆陸", "佰百", "柒七", "拾十", "捌八", "元圓", "玖九", "伍五"]
)
def test_one_equivalent_form_keeps_both_citations(pair, cut):
    raw = WORDS.replace(*pair)
    first, second = LEAD + raw[:cut], raw[cut:] + END + NET
    amount = fields(first, second)["amount"]
    assert amount["normalized"] == "23678.95" and amount["disposition"] == "needs_review"
    assert {VARIANT_WORDS, "CNY_WORDS_WRAPPED", "CNY_NET_CONTINUATION"} <= set(amount["reasons"])
    check = amount["cny_check"]
    assert check["status"] == "match" and check["computed"] == "23678.95"
    assert check["raw"] == raw[:cut] and check["continuation"]["raw"] == raw[cut:]
    assert financial_amount(raw) is None


@pytest.mark.parametrize(
    "words",
    [
        "贰万叁千陆佰柒拾捌元玖角四分",
        "贰万叁仟陆佰柒拾捌元玖角S分",
        "貳万參仟陆佰柒拾捌元玖角伍分",
        "两万叁仟陆佰柒拾捌元玖角伍分",
    ],
)
def test_multiple_changes_or_lookalikes_are_not_folded(words):
    assert spanning_capitals(LEAD + words[:6], words[6:] + END) is None


@pytest.mark.parametrize(
    "suffix",
    [
        END.replace("￥", ""),
        END.replace(".95", ""),
        END.replace("含税", "不含税"),
        END + "另加定金",
        END.replace(",", "."),
        END.replace(".95", ".9"),
    ],
)
def test_need_intact_numeric_source_and_scope(suffix):
    assert spanning_capitals(LEAD + "貳万叁", WORDS[3:] + suffix) is None


def test_fold_never_forces_agreement():
    amount = fields(LEAD + "贰万叁仟陆佰柒拾", "六元玖角伍分" + END)["amount"]
    assert amount["normalized"] is None and amount["cny_check"]["computed"] == "23676.95"
    assert {VARIANT_WORDS, "CNY_WORDS_MISMATCH"} <= set(amount["reasons"])
