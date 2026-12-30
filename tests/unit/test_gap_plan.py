"""Coverage repair prioritizes cited fields while accounting for every distinct location."""

from dataclasses import replace

import pytest

from omniocr.agent_runtime.handoffs import GapCoverage
from omniocr.pipeline.runner import _original_crop_fits
from omniocr.repair.actions import Capabilities
from omniocr.repair.diagnose import Diagnosis
from omniocr.repair.gaps import GAP_POLICY, dispatch_groups, gap_coverage, prioritize_gaps


def gap(key, region=(0, 0, 700, 35), atoms=()):
    return Diagnosis(key, "missing_region", 0, region, ["COVERAGE_GAP"], {}, "high", list(atoms))


def test_anchors_and_aligned_context_before_speculative_second_tries():
    raw = [
        gap("tall", (0, 0, 12, 630)),
        gap("wide"),
        gap("block", (15, 40, 44, 60)),
        gap("row", atoms=["line"]),
        gap("anchor", atoms=["cited"]),
        gap("neighbor", (10, 795, 65, 817)),
        replace(gap("date", (0, 790, 900, 930)), kind="date_band", critical_field=True),
    ]
    ranked = prioritize_gaps(raw, {"cited"})
    assert [d.diagnosis_id for d in ranked] == ["anchor", "neighbor", "row", "wide", "block", "tall", "date"]
    assert all(not d.evidence for d in raw)
    caps = Capabilities({"E09": "tesseract"}, frozenset({"E09"}))
    groups = list(dispatch_groups(ranked, caps, {"tesseract"}, withheld=False))
    assert [d.diagnosis_id for d, _ in groups[7:]] == ["wide", "block", "tall"]
    assert all(
        [a.kind for a in actions] == ["roi_recognize", "roi_variant_recognize", "human_review"]
        for _, actions in groups[:3]
    )
    assert all(
        a.policy_version == GAP_POLICY for d, actions in groups if d.kind == "missing_region" for a in actions
    )
    assert all(
        [a.kind for a in actions] == ["roi_variant_recognize", "human_review"] for _, actions in groups[7:]
    )
    assert len(caps.skipped) == 12


def test_no_priority_leak_across_pages_or_critical_slots():
    band = replace(gap("price"), kind="price_band", critical_field=True)
    other = replace(gap("other"), page_index=1)
    fixed = replace(gap("critical"), critical_field=True)
    ranked = prioritize_gaps([band, other, fixed, gap("same")], set())
    assert [d.diagnosis_id for d in ranked] == ["price", "same", "critical", "other"]
    assert ranked[0] is band and ranked[2] is fixed
    caps = Capabilities({"E09": "tesseract"}, frozenset({"E09"}))
    assert all(not actions for _, actions in dispatch_groups(ranked, caps, {"tesseract"}, withheld=True))
    assert not caps.skipped


@pytest.mark.parametrize(
    "box,limit,dpi,ok",
    [
        ((0, 0, 1500, 750), 4500000, 200, True),
        ((0, 0, 1500, 751), 8000000, 200, False),
        ((0, 0, 100, 160), 63999, 200, False),
        ((0, 0, 100, 160), 64000, 200, True),
        ((0, 0, 100, 160), 4500000, 300, False),
        ((-1, 2, 20, 60), 4500000, 200, False),
        ((0, 0, 100, 1602), 4500000, 200, False),
        ((2, 9, 2, 70), 4500000, 200, False),
    ],
)
def test_exact_dispatch_envelope(box, limit, dpi, ok):
    assert _original_crop_fits(dict(width_px=1500, height_px=1600, dpi=dpi), box, limit) == ok


def test_closed_counts_exclude_skips_and_human_decisions():
    diags = [gap("a"), gap("b"), gap("c"), replace(gap("d"), page_index=1)]
    trace = [
        dict(diagnosis_id=k, status=status)
        for k, status in [
            ("a", "skipped"),
            ("a", "handed_to_human"),
            ("b", "failed"),
            ("b", "accepted"),
            ("c", "rejected"),
            ("c", "skipped"),
            ("d", "accepted"),
            ("other", "accepted"),
        ]
    ]
    report = GapCoverage.model_validate(gap_coverage(diags, trace))
    report.check_totals(5, 5, 3)
    first, second = report.pages
    assert first.model_dump() == dict(
        page_index=0, total=3, tried=2, recovered=1, retried=1, recovered_on_retry=1
    )
    assert second.tried == second.total == second.recovered == 1 and second.retried == 0
    assert gap_coverage([], trace) is None
    for totals in [(4, 5, 3), (5, 4, 3), (5, 5, 1)]:
        with pytest.raises(ValueError):
            report.check_totals(*totals)
    for pages in ([second, first], [first, first]):
        with pytest.raises(ValueError):
            GapCoverage(pages=pages).check_totals(20, 20, 5)


@pytest.mark.parametrize(
    "invalid",
    [
        {"total": 0},
        {"tried": 3},
        {"recovered": 3},
        {"retried": 3},
        {"recovered_on_retry": 2},
        {"retried": 2, "recovered_on_retry": 0},
        {"page_index": -1},
        {"text": "hidden"},
    ],
)
def test_reject_impossible_or_untrusted_counts(invalid):
    page = dict(page_index=3, total=2, tried=2, recovered=1, retried=1, recovered_on_retry=1)
    with pytest.raises(ValueError):
        GapCoverage.model_validate({"pages": [{**page, **invalid}]})
