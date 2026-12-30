from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from omniocr.evaluation.cer import CerReport, edit_ops

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "ref,hyp,ops",
    [
        ("合同编号", "合同编号", (0, 0, 0)),
        ("合同编号", "合同编吗", (1, 0, 0)),
        ("合同编号", "合同号", (0, 1, 0)),
        ("合同", "合同编号号", (0, 0, 3)),
        ("abc", "", (0, 3, 0)),
        ("", "xyz", (0, 0, 3)),
        ("𠮷a", "a", (0, 1, 0)),  # non-BMP counts as one code point
        ("0O1l", "O0lI", (1, 1, 1)),  # del 0, O=O, 1->0, l=l, ins I; confusables never folded
    ],
)
def test_hand_computed(ref: str, hyp: str, ops: tuple[int, int, int]) -> None:
    assert edit_ops(ref, hyp) == ops


def test_report_buckets_and_over_100_percent() -> None:
    r = CerReport()
    r.add("a", "合同", "合同编号号")  # 3 insertions over N=2 -> 150%
    r.add("b", "", "噪声")
    r.add("c", "金额", "金额")
    assert r.items[0].cer == pytest.approx(1.5)
    assert r.items[1].cer is None
    assert r.micro_cer() == pytest.approx(3 / 4)
    js = r.to_json()
    assert js["empty_reference"] == {"count": 1, "insertions": 2} and js["sample_count"] == 2


def test_no_samples_is_null_not_zero() -> None:
    r = CerReport()
    r.add("e", "", "")
    assert r.micro_cer() is None and r.to_json()["micro_cer"] is None


@given(st.text(max_size=30), st.text(max_size=30))
def test_edit_distance_bounds(ref: str, hyp: str) -> None:
    s, d, i = edit_ops(ref, hyp)
    total = s + d + i
    assert abs(len(ref) - len(hyp)) <= total <= max(len(ref), len(hyp))
    assert len(ref) - d + i == len(hyp)
    assert (total == 0) == (ref == hyp)
