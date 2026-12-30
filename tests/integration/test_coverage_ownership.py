"""FR-36.3: text coverage is checked against an independent ink source; one detector's silence is not
proof of emptiness, and ownership deviations are located at the first wrong cell."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import select
from tests.conftest import _make_app
from tests.integration.test_fr02_inputs import _result

from omniocr.app_context import build_context
from omniocr.data_factory.synth import generate
from omniocr.engines.fixture import FixtureFaults
from omniocr.fusion.coverage import coverage_report, first_ownership_deviation
from omniocr.storage.models import ReviewItem

pytestmark = pytest.mark.integration


def _reasons(app) -> list[str]:  # type: ignore[no-untyped-def]
    with app.ctx.db.tenant_session(app.a.scope) as s:
        return [r for item in s.execute(select(ReviewItem)).scalars() for r in item.reason_codes]


def test_clean_document_is_fully_covered(app) -> None:  # type: ignore[no-untyped-def]
    res = app.submit(generate(11, pages=2), "k")
    app.ctx.runner().run_until_idle()
    ver = _result(app, res.job_id, "verify")
    assert set(ver["coverage"]) == {"0", "1"}
    for rep in ver["coverage"].values():
        assert rep["status"] == "complete", rep
        ink = next(s for s in rep["sources"] if s["source"] == "cv_ink_words")
        assert ink["ran"] and ink["boxes"] > 0
        assert next(s for s in rep["sources"] if s["source"] == "native_text")["ran"] is False
    assert not [r for r in _reasons(app) if r.startswith("COVERAGE_GAP")]


def test_lines_the_engine_dropped_are_reported_as_gaps(tmp_path: Path) -> None:
    ctx = build_context(tmp_path / "var", faults=FixtureFaults(truncate_lines=2))
    app = _make_app(ctx)
    res = app.submit(generate(11, pages=1), "k")
    ctx.runner().run_until_idle()
    rep = _result(app, res.job_id, "verify")["coverage"]["0"]
    assert rep["status"] == "gaps" and rep["gap_regions"]
    assert any(r.startswith("COVERAGE_GAP:") for r in _reasons(app))


def test_single_silent_source_never_proves_empty() -> None:
    assert coverage_report([], {"ink": []}).status == "unknown"
    assert coverage_report([], {"ink": [], "native": None}).status == "unknown"
    assert coverage_report([], {"ink": [], "layout": []}).status == "empty"
    assert coverage_report([], {"ink": None}).status == "unknown"


def test_specks_are_ignored_but_text_sized_ink_is_not() -> None:
    sources = {"ink": [(0, 0, 3, 3), (100, 100, 180, 120)]}
    rep = coverage_report([(0, 0, 50, 50)], sources, min_side_px=6)
    assert rep.status == "gaps" and rep.gap_regions == [(100, 100, 180, 120)]
    assert coverage_report([(90, 95, 200, 125)], sources, min_side_px=6).status == "complete"


def test_first_ownership_deviation_points_at_misattributed_value() -> None:
    expected = [["A", "100.00"], ["B", "100.00"], ["C", "250.00"]]
    assert first_ownership_deviation(expected, expected) is None
    shifted = [["A", "100.00"], ["B", "250.00"], ["C", "250.00"]]
    assert first_ownership_deviation(expected, shifted) == (1, 1, "250.00")
    # an unrelated wrong value is a recognition error, not an ownership deviation
    assert first_ownership_deviation(expected, [["A", "999"]]) is None


def test_truncated_source_cannot_clear_a_page_but_retains_observed_gaps() -> None:
    source = {"ink": [(10, 10, 60, 30)]}
    assert coverage_report(source["ink"], source, truncated=True).status == "unknown"
    assert coverage_report([], {"ink": [], "native": []}, truncated=True).status == "unknown"
    gaps = coverage_report([], source, truncated=True)
    assert gaps.status == "gaps" and gaps.gap_regions == source["ink"]


def test_high_dpi_ink_coordinates_match_the_original_render(app) -> None:  # type: ignore[no-untyped-def]
    res = app.submit(generate(11, pages=1), "high-dpi", options={"dpi": 300, "repair": "off"})
    app.ctx.runner().run_until_idle()
    page = _result(app, res.job_id, "render")["pages"][0]
    assert max(page["height_px"], page["width_px"]) > 2400
    report = _result(app, res.job_id, "verify")["coverage"]["0"]
    assert report["status"] == "complete", report
    assert report["gap_regions"] == []
    assert not [r for r in _reasons(app) if r.startswith("COVERAGE_GAP")]


def test_truncated_render_creates_page_review(app, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from omniocr.pipeline import runner

    run_worker = runner.run_worker

    def capped_worker(args, limits):  # type: ignore[no-untyped-def]
        result = run_worker(args, limits)
        if args[0] == "render":
            result["ink_truncated"] = True
        return result

    monkeypatch.setattr(runner, "run_worker", capped_worker)
    job = app.submit(generate(11, pages=1), "limited")
    app.ctx.runner().run_until_idle()
    verify = _result(app, job.job_id, "verify")
    page = verify["coverage"]["0"]
    assert page["truncated"] and page["status"] == "unknown"
    assert "COVERAGE_CHECK_TRUNCATED" in _reasons(app)
