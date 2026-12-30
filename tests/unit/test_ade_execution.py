"""Guard paired ADE study inputs without running an OCR provider."""

import pytest
from tools.evaluate_ade_execution import CONDITIONS, summarize


def observations():
    return [
        dict(
            source=source,
            condition=condition,
            engines={"E09": "local"},
            limit_units=100,
            limit_s=60,
            used_units=7,
            wall_s=1.0,
            status="succeeded",
            quality={"field_em": 0.5, "document_em": False},
        )
        for source in [0, 1]
        for condition in CONDITIONS
    ]


def test_requires_complete_matched_pairs():
    rows = observations()
    for bad in [[], rows[:-1], rows + rows[:1], rows[:-1] + rows[:1]]:
        with pytest.raises(ValueError, match="missing or duplicated"):
            summarize(bad)


@pytest.mark.parametrize("change", [{"limit_units": 99}, {"limit_s": 1}, {"engines": {"E09": "other"}}])
def test_requires_same_engine_versions_and_job_limits(change):
    rows = observations()
    rows[-1].update(change)
    with pytest.raises(ValueError, match="drift"):
        summarize(rows)


def test_two_sources_cannot_select_a_default():
    report = summarize(observations()[::-1])
    assert report["default_changed"] is False
    assert len(report["contrasts"]) == len(CONDITIONS) - 1
    assert all(c["status"] == "insufficient_evidence" for c in report["contrasts"].values())
