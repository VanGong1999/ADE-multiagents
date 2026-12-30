"""Page checks use the effective handoff, not the number of OCR calls in history."""

import io

import pytest
from fastapi.testclient import TestClient
from tests.integration.test_fr02_inputs import _result
from tests.integration.test_mobile_glm import OPTIONS
from tests.integration.test_mobile_glm import scoped as scoped
from tests.integration.test_review_handoff import _h, _principal

from omniocr.agent_runtime.handoffs import InvalidHandoff, check_port
from omniocr.api.app import create_app
from omniocr.observability.trace import _checked_gaps
from omniocr.pipeline.runner import _merge_successor, _read_gaps
from omniocr.sdk import Client

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("loss", ["scope_inactive", "reader_failed", None])
def test_committed_gap_only_on_the_bound_page(scoped, loss, monkeypatch):
    app, doc, glm, calls, _ = scoped
    job = app.ctx.intake.submit(
        app.a.scope,
        "coverage.pdf",
        io.BytesIO(doc.pdf),
        "coverage-001",
        OPTIONS,
        batch_key="batch-coverage-001",
    )
    if loss == "scope_inactive":
        glm.stop.touch()
    if loss == "reader_failed":
        monkeypatch.setattr("omniocr.engines.contract_glm._memory_available", lambda: False)
    app.ctx.runner().run_until_idle()
    _, viewer = _principal(app, "coverage-viewer", {"viewer"})
    with TestClient(create_app(app.ctx)) as c:

        def progress(key):
            rows = list(Client(str(c.base_url), key, http=c).jobs(batch_id=job.batch_id, include_steps=True))
            return rows[0]["progress"]

        summary = progress(app.a.api_key)["comparison"]
        assert "comparison" not in progress(viewer)
        nodes = c.get(f"/api/v1/jobs/{job.job_id}/trace", headers=_h(app.a.api_key)).json()["nodes"]
        first, second = next(n["page_outcomes"] for n in nodes if n["stage"] == "reconcile")
        assert first["comparison"] == "single_lineage" and "read_gap" not in first
        assert second.get("read_gap") == loss
        assert second["comparison"] == ("single_lineage" if loss else "conflict")
        assert summary["read_gaps"] == int(loss is not None)
        assert summary["pages"] == 2 and len(calls) == int(loss is None)
    legacy = _result(app, job.job_id, "reconcile").copy()
    legacy.pop("read_gaps")
    assert check_port("reconcile", legacy) == legacy
    with pytest.raises(InvalidHandoff):
        check_port("reconcile", legacy | {"read_gaps": {"0": "provider message"}})


def test_same_reader_recovered_empty_and_missing_are_distinct():
    base = {"engines": {"0": {"E09": {"status": "ok"}, "E10": {"status": "failed"}}}, "routes": {}}
    lines = {(0, "E09")}
    assert _read_gaps(base, [], lines) == {"0": "reader_failed"}
    recovered = _merge_successor(base, "recognize#2", {"engines": {"0": {"E10": {"status": "ok"}}}})
    assert _read_gaps(recovered, [], lines) == {"0": "empty_peer"}
    assert _read_gaps(recovered, [], set()) == {}
    assert _read_gaps(recovered, [], lines | {(0, "E10")}) == {}
    assert _read_gaps(recovered, ["physical_page:0"], lines) == {"0": "page_missing"}
    route = {"rejected": [{"engine": "E02", "reason": "outside_input_scope"}], "notes": ["E02:regional_only"]}
    single = {"engines": {"0": {"E10": {"status": "ok"}}}, "routes": {"0": route}}
    assert _read_gaps(single, [], set()) == {}
    route["rejected"][0]["reason"] = "health:cooldown"
    assert _read_gaps(single, [], set()) == {"0": "reader_unavailable"}


@pytest.mark.parametrize(
    "raw", [None, [], {"00": "reader_failed"}, {"2": "page_missing"}, {"1": "secret"}, {"1": {}}]
)
def test_bad_gap_receipts_are_unknown(raw):
    assert _checked_gaps(raw, 2) is None


def test_redacted_trace_cannot_recover_gap_details_from_batch_link(scoped):
    app, doc, glm, _, _ = scoped
    job = app.submit(doc, "trace-boundary", options=OPTIONS)
    glm.stop.touch()
    app.ctx.runner().run_until_idle()
    _, viewer = _principal(app, "trace-restricted", {"viewer"})
    with TestClient(create_app(app.ctx)) as c:

        def pages(key):
            response = c.get(f"/api/v1/jobs/{job.job_id}/trace", headers=_h(key))
            assert response.status_code == 200
            return next(n["page_outcomes"] for n in response.json()["nodes"] if n["stage"] == "reconcile")

        assert pages(app.a.api_key)[1]["read_gap"] == "scope_inactive"
        assert all("read_gap" not in row for row in pages(viewer))
