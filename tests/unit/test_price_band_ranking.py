from types import SimpleNamespace as NS

import pytest

from omniocr.extraction.contract_price import GROSS_ROLES
from omniocr.repair.diagnose import price_regions
from omniocr.review.clues import page_clues

TOTAL = "3.2 本合同含税总金额为人民币（大写）伍万陆仟元整"
HEADING = "合同价款的支付安排"


def pages(*lines):
    results = []
    candidates = []
    for i, text in enumerate(lines):
        atom = NS(
            atom_id=str(i),
            kind="line",
            localization="native",
            text=text,
            text_span=[0, len(text)],
            candidate_ids=[str(i)],
            polygon=[(10, 220), (1000, 220), (1000, 280), (10, 280)],
        )
        results.append(NS(page_index=i, atoms=[atom], height_px=3200, width_px=2000, render_dpi=250))
        candidates.append(NS(candidate_id=str(i), engine_id="E09", granularity="line"))
    return NS(candidates=candidates, pages=results)


@pytest.mark.parametrize("label", GROSS_ROLES)
def test_all_new_price_labels_have_review_navigation(label):
    text = "4.3 " + label + "为人民币（大写）陆万元整"
    rev = pages(HEADING, text)
    [chosen] = price_regions(rev, {0, 1}, {"0"})
    assert chosen.page_index == 1 and chosen.atom_ids == ["1"]
    bundle = {
        "document": {"pages": [dict(page_index=1, atoms=[vars(rev.pages[1].atoms[0])])]},
        "repair": {"price_bands": [{"atom_id": "1", "page_index": 1}]},
        "page_artifacts": {"1": "a"},
    }
    (clue,) = page_clues(bundle, "amount")
    assert clue["term"] == label and clue["price_band"] and clue["context_atom"] == "1"


@pytest.mark.parametrize("qualifier", ["预付款", "暂定", "按期支付", "保证金", "预计", "上年度"])
def test_never_replace_anchor_with_qualified_alternative(qualifier):
    rev = pages(HEADING, qualifier + TOTAL)
    [chosen] = price_regions(rev, {0, 1}, {"0"})
    assert chosen.page_index == 0


def test_ranking_respects_bound_and_page_scope():
    rev = pages(*([HEADING] * 9), TOTAL, TOTAL)
    selected = price_regions(rev, set(range(10)), set())
    assert len(selected) == 8 and selected[0].page_index == 9
    assert all(x.page_index != 10 for x in selected)
    assert price_regions(rev, {0}, {"0"})[0].page_index == 0
