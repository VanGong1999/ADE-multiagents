"""A grouped number spanning two lines is a comparison only."""

import pytest
from tests.unit.test_contract_names import fields

from omniocr.review.clues import attach_price_hints, page_clues, split_comparison

LABEL = "2.1.3 本合同价格为人民币（大写）壹拾贰万叁仟肆佰伍拾陆元整（￥123，"
END = "）（含税），其中，不含税人民币壹拾万"


@pytest.mark.parametrize("split", [0, 1, 2])
def test_split_inside_group(split: int) -> None:
    digits = "456.00"
    a, b = LABEL + digits[:split], digits[split:] + END
    check = split_comparison(a, b)
    assert check and check["status"] == "match"
    assert check["head"] == "￥123，" + digits[:split] and check["tail"] == digits[split:]
    assert not {"value", "normalized", "raw"} & set(check)
    assert fields(a, b)["amount"]["normalized"] is None


@pytest.mark.parametrize(
    ("a", "b"),
    [
        (LABEL.replace("合同价格", "首期付款"), "456.00" + END),
        (LABEL, "56.00" + END),
        (LABEL, "4456.00" + END),
        (LABEL.replace("，", "."), "456.00" + END),
        (LABEL, "456.00）（不含税）"),
        (LABEL, "456.00）（含税）至其他金额"),
        (LABEL.replace("￥", "羊"), "456.00" + END),
        (LABEL + "4", " 5 6.00" + END),
    ],
)
def test_reject_partial_role_or_number(a: str, b: str) -> None:
    assert split_comparison(a, b) is None


def test_comparison_only_when_both_lines_observed_in_same_block() -> None:
    lines = [
        dict(
            atom_id=str(i), parent_id="p", kind="line", polygon=[[1, 1], [2, 1], [2, 2]], page_index=1, text=t
        )
        for i, t in enumerate([LABEL + "4", "57.00" + END])
    ]
    bundle = {"page_artifacts": {"1": "p"}, "document": {"pages": [{"page_index": 1, "atoms": lines}]}}
    (clue,) = page_clues(bundle, "amount")
    assert clue["split_check"] and clue["context_atom"] == "0" and "price_hint" not in clue
    hits = [dict(line) for line in lines]
    attach_price_hints(bundle, hits[:1])
    assert "split_check" not in hits[0]
    lines[1]["parent_id"] = "q"
    attach_price_hints(bundle, hits)
    assert "split_check" not in hits[0]
    lines[1]["parent_id"] = "p"
    attach_price_hints(bundle, hits)
    assert hits[0]["split_check"]["status"] == "mismatch"
    assert not any("price_hint" in h for h in hits)
