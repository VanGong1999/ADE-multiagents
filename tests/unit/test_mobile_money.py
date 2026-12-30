"""A printed role, exact currency position and supported numeric syntax are independent checks."""

import pytest
from tests.unit.test_contract_names import fields

from omniocr.agent_runtime.handoffs import RegionalBand
from omniocr.extraction.contract_price import wrapped_price
from omniocr.repair.mobile_band import date_options, price_reading, valid_roi

HEAD = "2.1 本合同价格为人民币（大写）"
WORDS = "壹万贰仟元整"
LEAD = HEAD + WORDS
SUFFIX = "）（含税），其中，不含税价格人民币壹万"


@pytest.mark.parametrize("mark", ["￥", "¥ "])
@pytest.mark.parametrize("stack", [True, False])
def test_symbol_stays_outside_numeric_citation(mark, stack):
    parts = [HEAD, WORDS + "（" + mark] if stack else [LEAD + "（" + mark]
    f = fields(*parts, "  12,000.00元" + SUFFIX)["amount"]
    assert f["raw"] == "12,000.00元" and f["normalized"] == "12000.00"
    assert f["cny_check"]["status"] == "match"
    assert f["disposition"] == "needs_review"
    assert {"CNY_CURRENCY_WRAP", "CNY_NET_CONTINUATION"} <= set(f["reasons"])


@pytest.mark.parametrize(
    ("head", "tail"),
    [("￥12,", "000.00"), ("￥1", "2000.00"), ("￥", "12.000.00"), ("￥", "12.000,00"), ("￥", "12.00%")],
)
def test_currency_wrap_must_keep_numeric_literal(head, tail):
    assert wrapped_price(LEAD + "（" + head, tail + SUFFIX) is None


def test_damage_does_not_promote_net_figure():
    unclear = [HEAD + "壹万贰仟元", "整（￥12.000.00元" + SUFFIX + "（￥11,000.00元）"]
    comparison = price_reading(unclear)
    assert comparison == {
        "status": "ambiguous",
        "words": WORDS,
        "digits": "12.000.00",
        "computed": "12000.00",
    }
    unreadable = [HEAD + "壹万贰任元整", "（￥12,000.00" + SUFFIX + "（￥11,000.00元）"]
    assert price_reading(unreadable) == {"status": "unpaired", "digits": "12,000.00"}
    assert price_reading(unclear + unreadable) == {"status": "region_only"}
    assert price_reading([LEAD, "（￥12.000.00）（含税）另行支付"]) == {"status": "region_only"}


def test_date_options_preserve_line_order_and_month_precision():
    rows = date_options(
        [
            "签订日期：2026年10月",
            "交付日期：2026年11月4日",
            "签署日期：2026年11月23日",
            "签署日期：2026年2月30日",
        ]
    )
    assert [(r["line"], r["normalized"]) for r in rows] == [(1, "2026-10"), (3, "2026-11-23")]


def test_proof_cannot_change_reader_or_duplicate_a_line():
    data = dict(digest="a" * 64, page_index=0, atom_id="a", candidate_ids=["c"], roi=[0, 0, 1800, 550])
    assert RegionalBand(**data).engine is None
    for invalid in [
        {"engine": "E10"},
        {"invocation_id": "inv"},
        {"invocation_id": "inv", "engine": "E10", "candidate_ids": ["c", "c"]},
    ]:
        with pytest.raises(ValueError):
            RegionalBand.model_validate({**data, **invalid})
    assert not valid_roi([0, 0, 2000, 600])


def test_numeric_markers_do_not_point_to_a_suffix_or_duplicate():
    from omniocr.repair.mobile_band import numeric_line

    assert numeric_line(["￥123.00", "￥23.00"], "23.00") == 2
    assert numeric_line(["￥123.00", "￥123.00"], "123.00") is None
    assert numeric_line(["￥12,", "300.00"], "12,\n300.00") is None
