from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import select
from tests.conftest import _make_app

from omniocr.app_context import build_context
from omniocr.data_factory.synth import generate
from omniocr.engines.fixture import FixtureFaults
from omniocr.storage.models import ReviewItem, RevisionRow

pytestmark = pytest.mark.contract


def _run(tmp_path: Path, faults: FixtureFaults):
    ctx = build_context(tmp_path / "var", faults=faults)
    app = _make_app(ctx)
    res = app.submit(generate(9), "k")
    ctx.runner().run_until_idle()
    with ctx.db.tenant_session(app.a.scope) as s:
        rev = s.execute(select(RevisionRow)).scalar_one()
        reviews = [r for item in s.execute(select(ReviewItem)).scalars() for r in item.reason_codes]
        return res, rev.ir, reviews


def test_missing_bbox_is_never_fabricated(tmp_path: Path) -> None:
    _, bundle, reviews = _run(tmp_path, FixtureFaults(drop_bbox=True))
    atoms = [a for p in bundle["document"]["pages"] for a in p["atoms"]]
    assert atoms and all(a["polygon"] is None and a["localization"] == "unavailable" for a in atoms)
    for f in bundle["fields"]:
        for ev in f["evidence"]:
            assert ev["polygon"] is None and ev["localization"] == "unavailable"
        if f["raw"] is not None:
            assert "MISSING_GEOMETRY" in f["reasons"] and f["disposition"] == "needs_review"
    assert "MISSING_GEOMETRY" in reviews
    assert all(c["polygon"] is None for c in bundle["document"]["candidates"])


def test_missing_score_stays_null(tmp_path: Path) -> None:
    _, bundle, _ = _run(tmp_path, FixtureFaults(drop_score=True))
    cands = bundle["document"]["candidates"]
    assert cands and all(
        c["native_scores"] == [] and c["p_correct"] is None and c["ranking_score"] is None for c in cands
    )
    assert bundle["verification"]["candidates_without_native_score"] == len(cands)
    assert bundle["verification"]["auto_accept"] is False
    assert all(f["p_correct"] is None for f in bundle["fields"])


def test_scores_are_not_rescaled(tmp_path: Path) -> None:
    _, bundle, _ = _run(tmp_path, FixtureFaults())
    for c in bundle["document"]["candidates"]:
        assert c["native_scores"] == [
            {"engine_id": "FIXTURE", "name": "fixture_conf", "value": 1.0, "scale": "fixture_identity_0_1"}
        ]
        assert c["p_correct"] is None
    assert all(f["disposition"] != "accepted" for f in bundle["fields"])
