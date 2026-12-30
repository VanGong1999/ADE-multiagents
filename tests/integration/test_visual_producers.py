"""P2-F8: main-flow producers for text-only alignment (FR-14.4) and structured visual elements (FR-14.8).

Through the normal entry point a box-less engine's chosen lines are aligned by text to another source's
boxes, and CV42 checkboxes become their own atoms with measured state and bound label. Ambiguous text
stays unlocalized with every alternative, and malformed worker sidecars are dropped."""

from __future__ import annotations

import io
import json
import time

import pytest
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas
from sqlalchemy import select
from tests.conftest import _make_app
from tests.integration.test_fusion import _cand

from omniocr.app_context import build_context
from omniocr.data_factory.synth import generate
from omniocr.domain.ir import DocumentRevision, validate_structure
from omniocr.domain.states import QualityDisposition
from omniocr.engines.fixture import FixtureFaults
from omniocr.pipeline.runner import _valid_box, reconcile
from omniocr.storage.models import Job, WorkItem
from omniocr.storage.repo import Repo

pytestmark = pytest.mark.integration


def _drain(ctx, app, job_id: str) -> str:  # type: ignore[no-untyped-def]
    for _ in range(60):
        ctx.runner().run_until_idle()
        with ctx.db.tenant_session(app.a.scope) as s:
            status = s.execute(select(Job.status).where(Job.id == job_id)).scalar_one()
        if status not in ("queued", "running"):
            return str(status)
        time.sleep(0.1)
    raise AssertionError("job did not settle")


def _draft(ctx, app, job_id: str) -> tuple[DocumentRevision, dict]:  # type: ignore[no-untyped-def]
    with ctx.db.tenant_session(app.a.scope) as s:
        [item] = s.execute(
            select(WorkItem).where(WorkItem.job_id == job_id, WorkItem.node_id == "reconcile")
        ).scalars()
        blob = ctx.store.read(Repo(s, app.a.scope), item.result["draft_ir_artifact_id"], include_hidden=True)[
            1
        ]
        return DocumentRevision.model_validate(json.loads(blob)), dict(item.result)


def _figure() -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (400, 300), (120, 30, 200)).save(buf, "JPEG")
    return buf.getvalue()


def test_boxless_engine_lines_are_aligned_to_text_layer_boxes(tmp_path) -> None:
    ctx = build_context(tmp_path / "var", faults=FixtureFaults(drop_bbox=True))
    app = _make_app(ctx)
    res = app.submit(
        generate(11, figure_jpeg=_figure()), "al", options={"native_text": "auto", "mode": "compare"}
    )
    assert _drain(ctx, app, res.job_id) == "succeeded"
    rev, _ = _draft(ctx, app, res.job_id)
    assert validate_structure(rev) == []
    cands = {c.candidate_id: c for c in rev.candidates}
    lines = [a for a in rev.pages[0].atoms if a.kind == "line"]
    assert lines
    for a in lines:
        chosen = cands[a.candidate_ids[0]]
        assert chosen.engine_id == "FIXTURE" and chosen.polygon is None  # the engine gave no box
        assert a.localization == "aligned" and a.polygon is not None
        assert a.attributes["alignment_source"] == "PDF_TEXT"
        assert a.attributes["alignment_status"] == "aligned"
        box_ids = str(a.attributes["alignment_box_ids"]).split(",")
        assert all(cands[b].engine_id == "PDF_TEXT" and cands[b].polygon for b in box_ids)
        if len(box_ids) == 1:
            assert a.polygon == [tuple(p) for p in cands[box_ids[0]].polygon or []]
    block = next(a for a in rev.pages[0].atoms if a.kind == "block")
    assert block.localization == "aligned"


def _render(width: int = 600, height: int = 400) -> dict:
    return {
        "source_sha256": "0" * 64,
        "pages": [
            {
                "index": 0,
                "artifact_id": "art",
                "sha256": "1" * 64,
                "width_px": width,
                "height_px": height,
                "dpi": 150,
                "content_class": "content",
            }
        ],
    }


def _boxless(cid: str, engine: str, text: str) -> dict:
    return {**_cand(cid, engine, text, None), "localization": "unavailable"}  # type: ignore[arg-type]


def test_duplicate_text_stays_unlocalized_with_alternatives() -> None:
    recog = {
        "engines": {"0": {"E01": {"status": "ok", "lineage": "a"}, "E09": {"status": "ok", "lineage": "b"}}}
    }
    box = lambda y: [(50.0, y), (300.0, y), (300.0, y + 20), (50.0, y + 20)]  # noqa: E731
    cands = [_boxless("a0", "E01", "Total 100")]
    cands += [_cand("b0", "E09", "Total 100", box(50)), _cand("b1", "E09", "Total 100", box(200))]
    report: list[dict] = []
    rev = reconcile("doc", _render(), recog, cands, ["E01", "E09"], mode="compare", report=report)
    [line] = [a for a in rev.pages[0].atoms if a.kind == "line"]
    assert line.polygon is None and line.localization == "unavailable"
    assert line.attributes["alignment_status"] == "ambiguous"
    assert set(str(line.attributes["alignment_alternatives"]).split("|")) == {"b0", "b1"}
    assert report[0]["text_alignment"] == {"source": "E09", "aligned": 0, "ambiguous": 1, "unmatched": 0}


def test_unmatched_text_is_not_given_a_box() -> None:
    recog = {
        "engines": {"0": {"E01": {"status": "ok", "lineage": "a"}, "E09": {"status": "ok", "lineage": "b"}}}
    }
    cands = [_boxless("a0", "E01", "Completely different words")]
    cands += [
        _cand("b0", "E09", "Invoice number 42", [(50.0, 50.0), (300.0, 50.0), (300.0, 70.0), (50.0, 70.0)])
    ]
    rev = reconcile("doc", _render(), recog, cands, ["E01", "E09"], mode="compare")
    [line] = [a for a in rev.pages[0].atoms if a.kind == "line"]
    assert line.polygon is None and line.attributes["alignment_status"] == "unmatched"


def _form_pdf() -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.setFont("Helvetica", 14)
    c.drawString(72, 760, "Application form")
    c.rect(72, 700, 12, 12)
    c.line(74, 702, 82, 710)
    c.line(82, 702, 74, 710)
    c.drawString(92, 701, "Accept terms")
    c.rect(72, 670, 12, 12)
    c.drawString(92, 671, "Subscribe newsletter")
    c.save()
    return buf.getvalue()


def test_checkboxes_become_atoms_with_state_and_label(tmp_path) -> None:
    ctx = build_context(tmp_path / "var")
    app = _make_app(ctx)
    res = ctx.intake.submit(
        app.a.scope, "form.pdf", io.BytesIO(_form_pdf()), "cb", {"fields": [], "native_text": "auto"}
    )
    assert _drain(ctx, app, res.job_id) == "succeeded"
    rev, _ = _draft(ctx, app, res.job_id)
    assert validate_structure(rev) == []
    atoms = {a.atom_id: a for a in rev.pages[0].atoms}
    boxes = sorted((a for a in atoms.values() if a.kind == "checkbox"), key=lambda a: a.atom_id)
    assert [b.attributes["state"] for b in boxes] == ["checked", "unchecked"]
    assert [atoms[str(b.attributes["label_atom_id"])].text for b in boxes] == [
        "Accept terms",
        "Subscribe newsletter",
    ]
    for b in boxes:
        assert b.localization == "estimated" and b.attributes["detector"] == "CV42"
        assert b.disposition is QualityDisposition.PROVISIONAL  # never auto-accepted


def test_plain_document_has_no_checkbox_atoms(tmp_path) -> None:
    ctx = build_context(tmp_path / "var")
    app = _make_app(ctx)
    res = app.submit(generate(3), "plain")
    _drain(ctx, app, res.job_id)
    rev, _ = _draft(ctx, app, res.job_id)
    assert not any(a.kind == "checkbox" for p in rev.pages for a in p.atoms)


def test_enclosed_glyph_inside_a_text_line_is_not_a_checkbox() -> None:
    recog = {"engines": {"0": {"E01": {"status": "ok", "lineage": "a"}}}}
    line = [(50.0, 50.0), (400.0, 50.0), (400.0, 80.0), (50.0, 80.0)]
    cands = [_cand("a0", "E01", "甲方：南山物流集团", line)]
    glyph = {"box": [360, 52, 386, 78], "label_box": None, "fill": 0.48}
    real = {"box": [20, 52, 44, 76], "label_box": [50, 55, 120, 75], "fill": 0.3}
    report: list[dict] = []
    rev = reconcile("doc", _render(), recog, cands, ["E01"], report=report, controls={0: [glyph, real]})
    boxes = [a for a in rev.pages[0].atoms if a.kind == "checkbox"]
    assert [b.polygon[0] for b in boxes if b.polygon] == [(20, 52)]
    assert boxes[0].attributes["label_atom_id"] == "p0-l0"
    assert report[0]["checkbox_rejected"] == [
        {"box": [360, 52, 386, 78], "reason": "inside_text_line", "line": "p0-l0"}
    ]
    sym = [_cand("a0", "E01", "☑ 同意条款", line)]
    rev = reconcile("doc", _render(), recog, sym, ["E01"], controls={0: [glyph]})
    assert [a.kind for a in rev.pages[0].atoms].count("checkbox") == 1


@pytest.mark.parametrize(
    "box,ok",
    [
        ([10, 10, 30, 30], True),
        ([10, 10, 10, 30], False),
        ([-1, 10, 30, 30], False),
        ([10, 10, 30, 401], False),
        ([10, 10, 30], False),
        ([10.5, 10, 30, 30], False),
        ("10,10,30,30", False),
    ],
)
def test_worker_sidecar_boxes_are_validated(box, ok) -> None:  # type: ignore[no-untyped-def]
    assert _valid_box(box, 600, 400) is ok


@pytest.mark.parametrize("dpi", [150, 300])
def test_cjk_frame_glyphs_are_not_detected_as_checkboxes(dpi: int) -> None:
    import numpy as np
    import pypdfium2 as pdfium

    from omniocr.cv.base import luma
    from omniocr.cv.structure import FormControls

    for seed in range(8):
        pdf = pdfium.PdfDocument(generate(seed, pages=2).pdf)
        for i in range(len(pdf)):
            img = np.asarray(pdf[i].render(scale=dpi / 72).to_pil().convert("RGB"))[:, :, ::-1].copy()
            assert FormControls().controls(luma(img)) == [], (seed, i)
    pdf = pdfium.PdfDocument(_form_pdf())
    img = np.asarray(pdf[0].render(scale=dpi / 72).to_pil().convert("RGB"))[:, :, ::-1].copy()
    assert [c["state"] for c in FormControls().controls(luma(img))] == ["checked", "unchecked"]
