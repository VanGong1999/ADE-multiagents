"""FR-02.2 / FR-14.7 / P2-F7: a trusted PDF text layer enters recognition as its own lineage. Native
pages are read exactly with no OCR call; hybrid pages fuse the layer with OCR without duplicate lines;
the mock profile and an explicit ``off`` keep the OCR path."""

from __future__ import annotations

import shutil
from typing import Any

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient
from tests.conftest import _make_app
from tests.integration.test_fr02_inputs import _result

from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.data_factory.synth import SynthDoc, generate
from omniocr.engines.base import EngineResult, PageInput
from omniocr.pipeline.runner import NATIVE_ENGINE

pytestmark = pytest.mark.integration


class _Counting:
    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.calls = 0

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)

    def recognize(self, page: PageInput, timeout_s: float) -> EngineResult:
        self.calls += 1
        return self.inner.recognize(page, timeout_s)  # type: ignore[no-any-return]


def _app(tmp_path, profile: str = "cpu"):  # type: ignore[no-untyped-def]
    ctx = build_context(tmp_path / "var", profile=profile)
    counting = _Counting(ctx.providers["FIXTURE"])
    ctx.providers["FIXTURE"] = counting
    return _make_app(ctx), counting


def _figure() -> bytes:
    img = np.full((220, 320, 3), 200, np.uint8)
    cv2.rectangle(img, (30, 30), (290, 190), (70, 90, 110), -1)
    ok, jpg = cv2.imencode(".jpg", img)
    assert ok
    return bytes(jpg.tobytes())


def _run(app, doc: SynthDoc, **options: Any) -> tuple[str, dict[str, Any]]:  # type: ignore[no-untyped-def]
    res = app.submit(doc, "k", options={"engines": ["FIXTURE"], **options})
    app.ctx.runner().run_until_idle()
    with TestClient(create_app(app.ctx), raise_server_exceptions=False) as c:
        r = c.get(f"/api/v1/jobs/{res.job_id}/result", headers={"Authorization": f"Bearer {app.a.api_key}"})
    assert r.status_code == 200, r.text
    return res.job_id, r.json()


def _lines(result: dict[str, Any]) -> list[dict[str, Any]]:
    return [a for a in result["document"]["pages"][0]["atoms"] if a["kind"] == "line"]


def _gt_lines(doc: SynthDoc, page: int = 0) -> list[str]:
    return [ln["text"] for ln in doc.ground_truth["pages"][page]["lines"]]


def test_native_page_is_read_from_the_text_layer_without_ocr(tmp_path) -> None:  # type: ignore[no-untyped-def]
    app, fixture = _app(tmp_path)
    doc = generate(3)
    job_id, result = _run(app, doc)
    assert fixture.calls == 0
    from tests.integration.test_review_handoff import _principal

    _, viewer = _principal(app, "read-only-viewer", {"viewer"})
    with TestClient(create_app(app.ctx)) as c:
        limited = c.get(
            "/api/v1/jobs",
            params={"job_id": job_id, "include_steps": True},
            headers={"Authorization": f"Bearer {viewer}"},
        )
        assert "first_read" not in limited.json()["jobs"][0]["progress"]
        for key, visible in [(viewer, False), (app.a.api_key, True)]:
            trace = c.get(f"/api/v1/jobs/{job_id}/trace", headers={"Authorization": f"Bearer {key}"})
            initial = next(n for n in trace.json()["nodes"] if n["node_id"] == "recognize")
            assert ("first_read_pages" in initial) is visible
            if visible:
                assert initial["first_read_pages"] == [
                    {"page_index": 0, "dual": False, "readings": ["PDF_TEXT"], "failed": [], "empty": []}
                ]
        for include in (False, True):
            response = c.get(
                "/api/v1/jobs",
                params={"job_id": job_id, "include_progress": True, "include_steps": include},
                headers={"Authorization": f"Bearer {app.a.api_key}"},
            )
            receipt = response.json()["jobs"][0]["progress"].get("first_read")
            assert receipt == (
                {"pages": 1, "dual_ocr_pages": 0, "engine_pages": {"PDF_TEXT": 1}} if include else None
            )
    rec = _result(app, job_id, "recognize")
    native = rec["engines"]["0"][NATIVE_ENGINE]
    assert native["status"] == "ok" and native["lineage"] == "native_text_layer"
    assert native["observations"] == len(_gt_lines(doc))
    assert rec["routes"]["0"]["route_reason"] == "native_text_layer"
    assert rec["routes"]["0"]["selected"] == []
    lines = _lines(result)
    assert [a["text"] for a in lines] == _gt_lines(doc)
    assert all(a["localization"] == "native" and len(a["candidate_ids"]) == 1 for a in lines)
    native_cov = next(
        c for c in _result(app, job_id, "verify")["coverage"]["0"]["sources"] if c["source"] == "native_text"
    )
    assert native_cov["ran"] and native_cov["boxes"] == len(lines) and native_cov["gaps"] == 0
    render = _result(app, job_id, "render")
    assert render["pages"][0]["text_layer_artifact_id"]


def test_native_text_off_keeps_the_ocr_path(tmp_path) -> None:  # type: ignore[no-untyped-def]
    app, fixture = _app(tmp_path)
    job_id, _ = _run(app, generate(3), native_text="off")
    assert fixture.calls == 1
    engines = _result(app, job_id, "recognize")["engines"]["0"]
    assert NATIVE_ENGINE not in engines and engines["FIXTURE"]["status"] == "ok"
    notes = _result(app, job_id, "recognize")["routes"]["0"]["notes"]
    assert "family_capability_unavailable:native_text" not in notes


def test_mock_profile_defaults_to_ocr(tmp_path) -> None:  # type: ignore[no-untyped-def]
    app, fixture = _app(tmp_path, profile="mock")
    job_id, _ = _run(app, generate(3))
    assert fixture.calls == 1
    assert NATIVE_ENGINE not in _result(app, job_id, "recognize")["engines"]["0"]


def test_hybrid_page_fuses_text_layer_and_ocr_without_duplicates(tmp_path) -> None:  # type: ignore[no-untyped-def]
    app, fixture = _app(tmp_path)
    doc = generate(5, figure_jpeg=_figure())
    job_id, result = _run(app, doc)
    inspect = _result(app, job_id, "inspect")
    assert inspect["pages"][0]["page_class"] == "hybrid"
    assert inspect["pages"][0]["text_layer_trust"] == "trusted"
    rec = _result(app, job_id, "recognize")
    assert rec["routes"]["0"]["selected"] == ["FIXTURE"]
    assert (
        rec["engines"]["0"][NATIVE_ENGINE]["status"] == "ok"
        and rec["engines"]["0"]["FIXTURE"]["status"] == "ok"
    )
    lines = _lines(result)
    assert [a["text"] for a in lines] == _gt_lines(doc)
    assert all(len(a["candidate_ids"]) == 2 for a in lines)
    joins = _result(app, job_id, "reconcile")["joins"]
    assert joins[1]["accepted"] == ["page_text:0"]


def test_hybrid_disagreement_opens_page_review_and_reports_safe_counts(tmp_path) -> None:  # type: ignore[no-untyped-def]
    app, fixture = _app(tmp_path)
    fixture.inner.faults.truncate_lines = 2
    job_id, result = _run(app, generate(5, figure_jpeg=_figure()))
    joins = _result(app, job_id, "reconcile")["joins"]
    assert joins[1]["accepted"] == [] and joins[1]["outcome"] == "review"
    assert any(
        r["target"] == "page:0" and "OCR_SOURCE_CONFLICT" in r["reasons"]
        for r in result["verification"]["reviews"]
    )
    with TestClient(create_app(app.ctx)) as c:
        trace = c.get(
            f"/api/v1/jobs/{job_id}/trace", headers={"Authorization": f"Bearer {app.a.api_key}"}
        ).json()
        from tests.integration.test_review_handoff import Api, _principal

        _, reviewer = _principal(app, "hybrid-review", {"reviewer"})
        review_items = c.get(
            "/api/v1/reviews", params={"job_id": job_id}, headers={"Authorization": f"Bearer {reviewer}"}
        ).json()["reviews"]
        item = next(r for r in review_items if "OCR_SOURCE_CONFLICT" in r["reason_codes"])
        api = Api(c, result["document_id"])
        view = api.item(reviewer, item["id"])
        active = {"Authorization": f"Bearer {reviewer}"}
        criteria = {"include_review_counts": True, "source_conflicts_only": True, "job_id": job_id}
        (summary,) = c.get("/api/v1/jobs", params=criteria, headers=active).json()["jobs"]
        assert summary["pending_ocr_pages"] == 1
        conflicts = c.get(
            "/api/v1/reviews",
            params={"status": "pending", "job_id": job_id, "source_conflicts_only": True},
            headers=active,
        ).json()["reviews"]
        assert [r["id"] for r in conflicts] == [item["id"]]
        anchor = view.json()["atom_id"]
        assert anchor
        partial = api.evidence(reviewer, {"pages": [1]}, item["id"]).json()
        assert not partial["hits"] and not partial["coverage"]["complete"]
        refused = api.decide(
            reviewer, item["id"], view.headers["etag"], decision="accept", receipt_id=partial["receipt_id"]
        )
        assert refused.json()["code"] == "EVIDENCE_NOT_OBSERVED"
        expected = [line["atom_id"] for line in _lines(result)[2:]]
        assert len(expected) > 1
        first_only = api.evidence(reviewer, {"limit": 1}, item["id"]).json()
        assert first_only["hits"][0]["atom_id"] == anchor and not first_only["coverage"]["complete"]
        refused = api.decide(
            reviewer, item["id"], view.headers["etag"], decision="accept", receipt_id=first_only["receipt_id"]
        )
        assert refused.json()["code"] == "EVIDENCE_NOT_OBSERVED"
        receipt = api.evidence(reviewer, {"adjacent": 1}, item["id"]).json()
        assert [h["atom_id"] for h in receipt["hits"] if h["review_required"]] == expected
        assert receipt["pages"] == [0] and receipt["coverage"]["complete"]
        assert receipt["digest"] != first_only["digest"]
        actual = next(hit for hit in receipt["hits"] if hit["atom_id"] == anchor)
        assert [r["engine"] for r in actual["readings"]] == [NATIVE_ENGINE]
        assert actual["readings"][0]["text"] == actual["text"]
        completed = api.decide(
            reviewer, item["id"], view.headers["etag"], decision="accept", receipt_id=receipt["receipt_id"]
        )
        assert completed.status_code == 201 and completed.json()["status"] == "resolved"
        assert not c.get("/api/v1/jobs", params=criteria, headers=active).json()["jobs"]
        criteria["source_conflicts_only"] = False
        (updated,) = c.get("/api/v1/jobs", params=criteria, headers=active).json()["jobs"]
        assert (
            updated["pending_ocr_pages"] == 0 and updated["pending_reviews"] == summary["pending_reviews"] - 1
        )
    nodes = trace["nodes"]
    assert [n["stage"] for n in nodes if n["assignment"]["commit_owner"]] == ["finalize"]
    sources = next(n for n in nodes if n["stage"] == "recognize")["recognition_sources"]
    assert [(v["engine"], v["scope"]) for v in sources] == [("FIXTURE", "mock"), ("PDF_TEXT", "offline_real")]
    assert all(v["observations"] > 0 and v["status"] == "ok" for v in sources)
    rec = next(n for n in nodes if n["stage"] == "reconcile")
    assert rec["page_outcomes"] == [
        {"page_index": 0, "required": True, "received": True, "sources": 2, "comparison": "conflict"}
    ]


def test_unknown_native_text_option_is_rejected(tmp_path) -> None:  # type: ignore[no-untyped-def]
    app, _ = _app(tmp_path)
    with pytest.raises(Exception, match="native_text"):
        app.submit(generate(3), "k", options={"native_text": "always"})


def test_source_receipt_binds_selected_readings_only() -> None:
    from omniocr.review.handoff import _source_receipt, handle

    key = handle("doc", 1, "a")
    atom = {"kind": "line", "atom_id": "a", "page_index": 0, "candidate_ids": ["one", "two"], "text": "100"}
    other = dict(atom, atom_id="b", candidate_ids=["three"])
    one = {
        "candidate_id": "one",
        "engine_id": "native",
        "text": "100",
        "page_index": 0,
        "granularity": "line",
    }
    two = dict(one, candidate_id="two", engine_id="E09", text="108")
    three = dict(one, candidate_id="three")
    doc = {
        "document_id": "doc",
        "revision": 1,
        "pages": [{"atoms": [atom, other]}],
        "candidates": [one, two, three],
    }
    digest, readings = _source_receipt(doc, [key], {"a"}, "base")
    assert [r["text"] for r in readings[key]] == ["100", "108"]
    assert [r["number_spans"] for r in readings[key]] == [[(0, 3)], [(0, 3)]]
    other["candidate_ids"].append("two")
    shared, marked = _source_receipt(doc, [key], {"a"}, "base")
    assert shared != digest
    assert marked[key][1] == {"engine": "E09", "text": "108", "scope": "multiple_regions"}
    assert "scope" not in marked[key][0]
    assert all("number_spans" not in r for r in marked[key])
    rect = [[1, 1], [5, 1], [5, 4], [1, 4]]
    two.update(polygon=rect, localization="estimated")
    assert _source_receipt(doc, [key], {"a"}, "base")[0] == shared
    two["localization"] = "native"
    boxed, shown = _source_receipt(doc, [key], {"a"}, "base")
    assert boxed != shared and shown[key][1]["polygon"] == rect
    two["polygon"] = [[1, 1], [4, 1], [4, 4], [1, 4]]
    assert _source_receipt(doc, [key], {"a"}, "base")[0] != boxed
    for bad in (None, [], [[0, 0]] * 4, [[1, 1], [4, 2]], [[0, 0], [1, 1], [float("nan"), 2]]):
        two["polygon"] = bad
        assert _source_receipt(doc, [key], {"a"}, "base")[0] == shared
    two.pop("polygon")
    two.pop("localization")
    other["candidate_ids"].pop()
    three["text"] = "unseen"
    assert digest == _source_receipt(doc, [key], {"a"}, "base")[0]
    two["text"] = "109"
    assert digest != _source_receipt(doc, [key], {"a"}, "base")[0]


def test_verify_trusted_layer_keeps_both_readings(tmp_path):
    from omniocr.data_factory.invoice import generate_invoice

    for mode, expected in [
        ("auto", {NATIVE_ENGINE}),
        ("verify", {NATIVE_ENGINE, "FIXTURE"}),
        ("off", {"FIXTURE"}),
    ]:
        app, fixture = _app(tmp_path / mode)
        try:
            job_id, _ = _run(app, generate_invoice(21), native_text=mode)
            result = _result(app, job_id, "recognize")
            assert set(result["engines"]["0"]) == expected
            assert fixture.calls == int("FIXTURE" in expected)
            if len(expected) > 1:
                page = result["engines"]["0"]
                assert page[NATIVE_ENGINE]["lineage"] != page["FIXTURE"]["lineage"]
                assert result["routes"]["0"]["route_reason"] != "native_text_layer"
        finally:
            app.ctx.db.dispose()


@pytest.mark.skipif(not shutil.which("tesseract"), reason="requires local Tesseract")
def test_verify_manual_language_still_selects_raster_only(tmp_path):
    from omniocr.data_factory.invoice import generate_invoice

    app, _ = _app(tmp_path)
    try:
        job_id, _ = _run(
            app, generate_invoice(21), engines=["E09"], native_text="verify", page_languages={"0": "eng"}
        )
        result = _result(app, job_id, "recognize")
        assert set(result["engines"]["0"]) == {"E09"}
        assert result["engines"]["0"]["E09"]["status"] == "ok"
        assert result["routes"]["0"]["analysis"]["manual_language"]
    finally:
        app.ctx.db.dispose()


@pytest.mark.skipif(not shutil.which("tesseract"), reason="requires local Tesseract")
def test_verify_uses_distinct_pdf_and_raster_sources(tmp_path):
    from omniocr.data_factory.invoice import generate_invoice

    app, _ = _app(tmp_path)
    try:
        job_id, _ = _run(app, generate_invoice(21), engines=["E09"], native_text="verify", languages="eng")
        with TestClient(create_app(app.ctx)) as c:
            headers = {"Authorization": f"Bearer {app.a.api_key}"}
            response = c.get(
                "/api/v1/jobs", params={"job_id": job_id, "include_steps": True}, headers=headers
            )
            progress = response.json()["jobs"][0]["progress"]
            assert progress["first_read"] == {
                "pages": 1,
                "dual_ocr_pages": 0,
                "engine_pages": {"PDF_TEXT": 1, "E09": 1},
            }
            comparison = progress["comparison"]
        assert comparison["pages"] == comparison["multiple_lineages"] == 1
        assert comparison["agree"] + comparison["conflict"] == 1
        page = _result(app, job_id, "recognize")["engines"]["0"]
        assert set(page) == {NATIVE_ENGINE, "E09"}
        assert page["E09"]["scope"] == "offline_real"
    finally:
        app.ctx.db.dispose()


def test_spanning_invoice_reading_retains_context_without_becoming_a_cell_value(tmp_path):
    from tests.integration.test_review_handoff import Api, _principal

    from omniocr.data_factory.invoice import generate_invoice

    app, _ = _app(tmp_path)
    try:
        invoice = generate_invoice(21)
        # Simulate one detector returning a single box around two invoice lines.
        lines = invoice.ground_truth["pages"][0]["lines"]
        first, second = lines[:2]
        a, b = first["bbox_pt"], second["bbox_pt"]
        merged = first["text"] + " " + second["text"]
        lines[:2] = [
            {
                **first,
                "text": merged,
                "bbox_pt": [min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])],
            }
        ]
        job, result = _run(app, invoice, native_text="verify")
        _, reviewer = _principal(app, "invoice-reviewer", {"reviewer"})
        with TestClient(create_app(app.ctx)) as c:
            api = Api(c, result["document_id"])
            items = c.get(
                "/api/v1/reviews", params={"job_id": job}, headers={"Authorization": f"Bearer {reviewer}"}
            ).json()["reviews"]
            item = next(r for r in items if "OCR_SOURCE_CONFLICT" in r["reason_codes"])
            receipt = api.evidence(reviewer, {"adjacent": 1}, item["id"]).json()
            hits = [h for h in receipt["hits"] if any(r["text"] == merged for r in h["readings"])]
            assert len(hits) >= 2
            for hit in hits:
                assert hit["text"] != merged
                candidate = next(c for c in result["document"]["candidates"] if c["text"] == merged)
                assert candidate["polygon"] and candidate["polygon"] != hit["polygon"]
                assert {
                    "text": merged,
                    "engine": "FIXTURE",
                    "scope": "multiple_regions",
                    "polygon": candidate["polygon"],
                } in hit["readings"]

            import io
            import json
            import zipfile

            import openpyxl

            from omniocr.sdk import Client

            sdk = Client(str(c.base_url), app.a.api_key, http=c)
            endpoint = "/api/v1/exports/batch"
            invalid = c.post(
                endpoint,
                headers={"Authorization": f"Bearer {app.a.api_key}"},
                json={"format": "json", "job_ids": [job], "include_ocr_conflicts": True},
            )
            assert invalid.status_code == 422 and invalid.json()["code"] == "INVALID_BATCH"

            def workbook(locale, enabled):
                data = sdk.export_batch([job], workbook_locale=locale, include_ocr_conflicts=enabled)
                with zipfile.ZipFile(io.BytesIO(data)) as archive:
                    return openpyxl.load_workbook(io.BytesIO(archive.read("summary.xlsx")))

            assert "OCR conflicts" not in workbook("en", False).sheetnames
            candidates = {c["candidate_id"]: c for c in result["document"]["candidates"]}
            for locale, tab, spanning in [
                ("en", "OCR conflicts", "Multiple regions"),
                ("zh-CN", "OCR 分歧", "跨多个区域"),
            ]:
                sheet = workbook(locale, True)[tab]
                assert sheet.freeze_panes == "C2" and sheet.auto_filter.ref
                rows = list(sheet.values)[1:]
                required = [h for h in receipt["hits"] if h["review_required"]]
                assert {row[6] for row in rows} == {h["atom_id"] for h in required}
                for hit in required:
                    subset = [r for r in rows if r[6] == hit["atom_id"]]
                    assert [(r[8], r[9]) for r in subset] == [
                        (v["engine"], v["text"]) for v in hit["readings"]
                    ]
                    for row in subset:
                        assert row[3] == "1" and row[7] == hit["text"] and row[13:15] == (item["id"], job)
                        assert candidates[row[11]]["text"] == row[9]
                        assert json.loads(row[12]) == candidates[row[11]]["polygon"]
                shared = [r for r in rows if r[9] == merged]
                assert len(shared) >= 2 and all(r[10] == spanning for r in shared)

    finally:
        app.ctx.db.dispose()


def test_transparent_amount_forces_image_read_and_explains_route(tmp_path, monkeypatch):
    from reportlab.pdfgen.canvas import Canvas

    draw = Canvas.showPage

    def with_hidden_price(canvas):
        canvas.saveState()
        canvas.setFillAlpha(0)
        canvas.drawString(55, 50, "TOTAL 9128.50")
        canvas.restoreState()
        draw(canvas)

    monkeypatch.setattr(Canvas, "showPage", with_hidden_price)
    doc = generate(3)
    app, fixture = _app(tmp_path)
    job_id, result = _run(app, doc, native_text="verify")
    assert fixture.calls == 1
    assert NATIVE_ENGINE not in _result(app, job_id, "recognize")["engines"]["0"]
    assert [a["text"] for a in _lines(result)] == _gt_lines(doc)
    with TestClient(create_app(app.ctx)) as client:
        trace = client.get(
            f"/api/v1/jobs/{job_id}/trace", headers={"Authorization": f"Bearer {app.a.api_key}"}
        ).json()
    node = next(n for n in trace["nodes"] if n["node_id"] == "recognize")
    assert node["page_routes"][0]["hidden_text"] is True
    assert node["page_routes"][0]["layer"] == "untrusted"
    assert "9128.50" not in str(trace)


@pytest.mark.parametrize("mode", ["auto", "verify"])
def test_clipped_native_text_forces_full_page_ocr(tmp_path, monkeypatch, mode):
    import json
    from pathlib import Path

    from omniocr.pipeline import runner

    original = runner.run_worker

    def clipped(*args, **kwargs):
        result = original(*args, **kwargs)
        if result.get("text_path"):
            path = Path(result["text_path"])
            layer = json.loads(path.read_bytes())
            assert len(layer["lines"]) > 1
            layer.update(truncated=True, lines=layer["lines"][:1])
            path.write_text(json.dumps(layer))
        return result

    monkeypatch.setattr(runner, "run_worker", clipped)
    app, fixture = _app(tmp_path)
    doc = generate(3)
    job_id, result = _run(app, doc, native_text=mode)
    assert fixture.calls == 1
    rec = _result(app, job_id, "recognize")
    assert NATIVE_ENGINE not in rec["engines"]["0"]
    assert rec["routes"]["0"]["analysis"]["layer_truncated"]
    assert [a["text"] for a in _lines(result)] == _gt_lines(doc)
    with TestClient(create_app(app.ctx)) as c:
        trace = c.get(f"/api/v1/jobs/{job_id}/trace", headers={"Authorization": f"Bearer {app.a.api_key}"})
        node = next(n for n in trace.json()["nodes"] if n["node_id"] == "recognize")
        assert node["page_routes"][0]["layer_truncated"] is True
        assert node["page_routes"][0]["selected"] == ["FIXTURE"]


def test_oversized_pdf_line_only_reroutes_affected_page(tmp_path, monkeypatch):
    from reportlab.pdfgen import canvas

    show_page = canvas.Canvas.showPage

    def add_footer(pdf):
        if pdf.getPageNumber() == 1:
            pdf.setFont("Helvetica", 0.35)
            pdf.drawString(24, 12, "A" * 2010)
        show_page(pdf)

    with monkeypatch.context() as patch:
        patch.setattr(canvas.Canvas, "showPage", add_footer)
        doc = generate(12, pages=2)

    app, fixture = _app(tmp_path)
    job_id, _ = _run(app, doc)
    rec = _result(app, job_id, "recognize")
    assert fixture.calls == 1
    assert rec["routes"]["0"]["analysis"]["layer_truncated"]
    assert NATIVE_ENGINE not in rec["engines"]["0"]
    assert rec["routes"]["1"]["route_reason"] == "native_text_layer"
    assert rec["engines"]["1"][NATIVE_ENGINE]["status"] == "ok"
