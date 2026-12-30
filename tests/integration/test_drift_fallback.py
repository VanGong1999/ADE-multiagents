"""FR-36.6: production drift contracts auto-acceptance and automatic repair, keeps the local baseline
and the reasons, and never enables anything by itself."""

from __future__ import annotations

import shutil

import pytest
from tests.conftest import _make_app
from tests.integration.test_fr02_inputs import _result

from omniocr.app_context import build_context
from omniocr.data_factory.synth import generate, ruled_table
from omniocr.routing.drift import (
    DRIFT_BASELINE_FILE,
    JobFeatures,
    build_baseline,
    features_from_json,
    safe_defaults,
    window_drift,
)

pytestmark = pytest.mark.integration


def _job(
    source: str = "pdf_scan", lang: str = "eng", layout: str = "general", model: str = "m1"
) -> JobFeatures:
    return JobFeatures(source, frozenset({layout}), lang, frozenset({model}), "p1")


def test_window_and_job_checks_only_contract() -> None:
    base = build_baseline("b1", "synthetic:dev", [_job()] * 9 + [_job(lang="chi_sim")], min_window=5)
    assert base.shares["language"] == {"eng": 0.9, "chi_sim": 0.1}

    small = window_drift(base, [_job()] * 3)
    assert small.status == "unknown"
    assert safe_defaults(base, _job(), small).auto_accept_allowed is False
    assert safe_defaults(base, _job(), small).auto_repair_allowed is True

    stable = window_drift(base, [_job()] * 9 + [_job(lang="chi_sim")])
    assert stable.status == "stable" and stable.distances["language"] == 0.0
    ok = safe_defaults(base, _job(), stable)
    assert ok.auto_accept_allowed and ok.auto_repair_allowed and ok.reasons == []

    shifted = window_drift(base, [_job(lang="chi_sim")] * 6)
    assert shifted.status == "drifted" and shifted.distances["language"] == 0.9
    bad = safe_defaults(base, _job(), shifted)
    assert not bad.auto_accept_allowed and not bad.auto_repair_allowed and "window_drifted" in bad.reasons

    assert safe_defaults(base, _job(source="image"), stable).reasons == ["out_of_support:source=image"]
    assert safe_defaults(base, _job(model="m2"), stable).reasons == ["unseen_model:m2"]
    assert safe_defaults(None, _job(), stable).reasons == ["no_drift_baseline"]
    with pytest.raises(ValueError):
        build_baseline("b2", "x", [_job(), JobFeatures("pdf_scan", frozenset(), "eng", frozenset(), "p2")])


def test_without_baseline_auto_accept_stays_off_and_repair_unchanged(app) -> None:  # type: ignore[no-untyped-def]
    res = app.submit(generate(3), "nb")
    app.ctx.runner().run_until_idle()
    ver = _result(app, res.job_id, "verify")
    assert ver["drift"]["reasons"] == ["no_drift_baseline"] and ver["drift"]["auto_repair_allowed"] is True
    assert ver["auto_accept"] is False and "drift:no_drift_baseline" in ver["auto_accept_reason"]


def _reopen(app, var):  # type: ignore[no-untyped-def]
    app.ctx.db.dispose()
    return type(app)(build_context(var, profile="cpu"), app.a, app.b)


@pytest.mark.skipif(shutil.which("tesseract") is None, reason="tesseract not installed")
def test_language_or_model_drift_hands_repair_to_people(tmp_path) -> None:  # type: ignore[no-untyped-def]
    var = tmp_path / "var"
    app = _make_app(build_context(var, profile="cpu"))
    opts = {"engines": ["E09"], "native_text": "off"}
    seen = []
    for i in range(2):
        r = app.submit(ruled_table(5 + i), f"b{i}", options=opts)
        app.ctx.runner().run_until_idle()
        seen.append(features_from_json(_result(app, r.job_id, "verify")["drift"]["features"]))
    base = build_baseline("local-1", "synthetic:ruled_table", seen, min_window=2)
    (var / DRIFT_BASELINE_FILE).write_text(base.model_dump_json())
    app = _reopen(app, var)
    assert app.ctx.drift_baseline == base
    same = app.submit(ruled_table(5), "same", options=opts)
    app.ctx.runner().run_until_idle()
    ver = _result(app, same.job_id, "verify")["drift"]
    assert ver["reasons"] == [] and ver["window"]["status"] == "stable" and ver["baseline_id"] == "local-1"
    assert _result(app, same.job_id, "repair")["accepted"] == 1

    other = app.submit(ruled_table(5), "lang", options={**opts, "languages": "eng+chi_sim"})
    app.ctx.runner().run_until_idle()
    ver = _result(app, other.job_id, "verify")
    assert ver["drift"]["reasons"] == ["out_of_support:language=eng+chi_sim"]
    assert (
        ver["drift"]["auto_repair_allowed"] is False and "drift:out_of_support" in ver["auto_accept_reason"]
    )
    rep = _result(app, other.job_id, "repair")
    assert rep["accepted"] == 0 and rep["exit_reason"] == "human_review" and rep["diagnoses"] >= 1
    route_before = _result(app, same.job_id, "recognize")["routes"]
    assert _result(app, other.job_id, "recognize")["routes"]["0"]["selected"] == route_before["0"]["selected"]

    (var / DRIFT_BASELINE_FILE).write_text(
        base.model_copy(update={"model_lineages": frozenset()}).model_dump_json()
    )
    app = _reopen(app, var)
    new_model = app.submit(ruled_table(5), "model", options=opts)
    app.ctx.runner().run_until_idle()
    reasons = _result(app, new_model.job_id, "verify")["drift"]["reasons"]
    assert any(r.startswith("unseen_model:tesseract@") for r in reasons)
    assert _result(app, new_model.job_id, "repair")["exit_reason"] == "human_review"
