"""Native vertical grouping requires measured cell ownership and preserves independent disagreement."""

import pytest

from omniocr.domain.table_grid import GridCell, TableGrid
from omniocr.fusion.align import Member, align_page
from omniocr.fusion.arbitrate import arbitrate
from omniocr.fusion.vertical_native import combine_native_columns, native_column_groups


def _candidates(texts: list[str], tops: list[int]) -> list[dict]:
    return [
        {
            "data": {
                "candidate_id": f"native-{i}",
                "text": text,
                "polygon": [(4, y), (14, y), (14, y + 10), (4, y + 10)],
            }
        }
        for i, (text, y) in enumerate(zip(texts, tops, strict=True))
    ]


GRID = TableGrid((0, 0, 20, 100), [0, 100], [0, 20], [GridCell(0, 0, 1, 1, (0, 0, 20, 100))])


def test_native_column_selects_original_candidates_jointly_in_vertical_order() -> None:
    candidates = _candidates(["购", "买", "方"], [5, 20, 35])
    groups = native_column_groups(candidates, [GRID])
    assert groups == [["native-0", "native-1", "native-2"]]
    members = [
        Member(c["data"]["candidate_id"], "native", "pdf", c["data"]["text"], c["data"]["polygon"], i)
        for i, c in enumerate(candidates)
    ]
    [column] = combine_native_columns(align_page(0, {"native": members}), groups)
    decision = arbitrate(column)
    assert decision.text == "购买方"
    assert decision.chosen == ["native-0", "native-1", "native-2"]


@pytest.mark.parametrize(
    ("texts", "tops"), [(["1", "2", "3"], [5, 20, 35]), (["购", "买", "方"], [0, 40, 80])]
)
def test_numbers_and_disconnected_rows_are_not_vertical_labels(texts: list[str], tops: list[int]) -> None:
    assert native_column_groups(_candidates(texts, tops), [GRID]) == []


def test_characters_in_separate_table_rows_are_never_combined() -> None:
    grid = TableGrid(
        (0, 0, 20, 60),
        [0, 20, 40, 60],
        [0, 20],
        [GridCell(i, 0, 1, 1, (0, i * 20, 20, (i + 1) * 20)) for i in range(3)],
    )
    assert native_column_groups(_candidates(["甲", "乙", "丙"], [5, 25, 45]), [grid]) == []


def test_grouping_never_discards_an_aligned_independent_conflict() -> None:
    candidates = _candidates(["购", "买", "方"], [5, 20, 35])
    members = [
        Member(c["data"]["candidate_id"], "native", "pdf", c["data"]["text"], c["data"]["polygon"], i)
        for i, c in enumerate(candidates)
    ]
    independent = Member("other", "independent", "other-model", "销", members[0].polygon, 0)
    regions = align_page(0, {"native": members, "independent": [independent]})
    kept = combine_native_columns(regions, native_column_groups(candidates, [GRID]))
    assert len(kept) == 3
    conflicting = next(r for r in kept if any(m.candidate_id == "other" for m in r.members))
    assert arbitrate(conflicting).status.value == "needs_review"
