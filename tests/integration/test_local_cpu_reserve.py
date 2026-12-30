"""A failed local page may use its already-authorized alternate in balanced mode."""

import pytest
from sqlalchemy import select
from tests.conftest import _make_app
from tests.integration.test_fr02_inputs import _result

from omniocr.app_context import build_context
from omniocr.data_factory.invoice import generate_invoice
from omniocr.engines.base import EngineError, EngineErrorCode, EngineResult, RawObservation
from omniocr.engines.ppv5 import MobileCPU
from omniocr.engines.tesseract import TesseractCliProvider
from omniocr.observability.trace import _local_route
from omniocr.pipeline.kill_switch import KillSwitches
from omniocr.storage.models import Invocation, RevisionRow, WorkItem

pytestmark = pytest.mark.integration


def run_job(
    tmp_path,
    monkeypatch,
    primary,
    *,
    languages="chi_sim",
    mode="balanced",
    stop=False,
    manual=False,
    with_peers=False,
):
    def setup(self, folder):
        self.root = folder
        self.stop = folder / "disabled"

    sent = []

    def infer(self, page, timeout_s):
        e = self.engine_id
        assert not page.roi
        sent.append((page.page_index, e))
        if page.page_index == 0 and len(sent) == 1:
            if stop:
                KillSwitches(ctx.db).engage("engine", "E09", "operator stop", "ops")
            if primary == "failed":
                raise EngineError(EngineErrorCode.TIMEOUT)
        empty = primary == "empty" and len(sent) == 1
        return EngineResult(
            e,
            self.version(),
            []
            if empty
            else [RawObservation("line", f"Observed {e}", [(100, 100), (300, 100), (300, 140), (100, 140)])],
            b"{}",
            "application/json",
            "mock",
            lineage="tesseract" if e == "E09" else "ppocrv5-mobile",
            input_variant=page.input_variant,
        )

    monkeypatch.setattr(MobileCPU, "__init__", setup)
    monkeypatch.setattr(MobileCPU, "recognize", infer)
    monkeypatch.setattr(TesseractCliProvider, "recognize", infer)
    monkeypatch.setattr(TesseractCliProvider, "version", lambda self: "test")
    ctx = build_context(tmp_path / "var", profile="cpu", ppocr_models=tmp_path)
    app = _make_app(ctx)
    options = dict(
        engines=["E10"] if manual else ["E09", "E10"],
        mode=mode,
        native_text="off",
        repair="off",
        languages=languages,
    )
    doc = generate_invoice(712015, rows=26 if with_peers else 8)
    job = app.submit(doc, "one", options=options)
    ctx.runner().run_until_idle()
    rec = _result(app, job.job_id, "recognize")
    with ctx.db.tenant_session(app.a.scope) as s:
        calls = s.scalars(
            select(Invocation).where(Invocation.job_id == job.job_id, Invocation.tool == "ocr.recognize")
        ).all()
        assert len(calls) == len(sent)
        assert all(c.wire_digest for c in calls)
        assert (
            len(
                s.scalars(
                    select(WorkItem).where(WorkItem.job_id == job.job_id, WorkItem.stage == "recognize")
                ).all()
            )
            == 1
        )
        [rev] = s.scalars(select(RevisionRow).where(RevisionRow.job_id == job.job_id)).all()
        texts = [c["text"] for c in rev.ir["document"]["candidates"]]
    ctx.db.dispose()
    route = rec["routes"]["0"]
    return sent, route, _local_route(route, rec["engines"]["0"]), texts


@pytest.mark.parametrize(
    ("cause", "lang", "first", "backup"),
    [("failed", "chi_sim", "E10", "E09"), ("empty", "eng", "E09", "E10")],
)
def test_recover_only_failed_or_empty_page_with_checked_trace(
    tmp_path, monkeypatch, cause, lang, first, backup
):
    sent, route, view, texts = run_job(tmp_path, monkeypatch, cause, languages=lang, with_peers=True)
    assert sent == [(0, first), (0, backup), (1, first)]
    assert route["waves"] == [[first], [backup]] and route["calls_after"] == 2 and not route["rejected"]
    assert view == {
        "local_route": {
            "reason": "table" if lang == "chi_sim" else "english",
            "scheduled": 1,
            "limit": 6,
            "recovery": {"cause": cause, "engine": backup, "outcome": "read"},
        }
    }
    assert texts == [f"Observed {backup}", f"Observed {first}"]


@pytest.mark.parametrize("case", ["normal", "manual", "fast", "revoked"])
def test_no_dispatch_on_success_single_engine_fast_or_live_stop(tmp_path, monkeypatch, case):
    sent, route, view, _ = run_job(
        tmp_path,
        monkeypatch,
        "read" if case == "normal" else "empty",
        mode="fast" if case == "fast" else "balanced",
        stop=case == "revoked",
        manual=case == "manual",
    )
    assert sent == [(0, "E10")]
    assert route["waves"] == [["E10"]] and "recovery" not in view.get("local_route", {})
