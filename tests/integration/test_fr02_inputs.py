"""FR-02.1–02.5: formats, page classification, render geometry, checkpoints, searchable PDF."""

from __future__ import annotations

import hashlib
import io
import json
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np
import pypdfium2 as pdfium
import pytest
from PIL import Image
from reportlab.pdfgen import canvas
from sqlalchemy import select

from omniocr.cv import fixtures as fx
from omniocr.data_factory.synth import SynthDoc, generate
from omniocr.intake.pdf_classify import PageFeatures, classify, garbled_ratio
from omniocr.intake.sandbox import SandboxError, run_worker
from omniocr.intake.validate import MediaRejected, validate_media
from omniocr.storage.models import Job, PageRow, WorkItem

pytestmark = pytest.mark.integration


def _pdf_page_image(doc: SynthDoc, index: int = 0, dpi: int = 150) -> Image.Image:
    pdf = pdfium.PdfDocument(doc.pdf)
    try:
        return pdf[index].render(scale=dpi / 72).to_pil().convert("RGB")
    finally:
        pdf.close()


def _encode(frames: list[Image.Image], fmt: str) -> bytes:
    buf = io.BytesIO()
    if fmt == "TIFF" and len(frames) > 1:
        frames[0].save(buf, format="TIFF", save_all=True, append_images=frames[1:])
    else:
        frames[0].save(buf, format=fmt, **({"lossless": True} if fmt == "WEBP" else {}))
    return buf.getvalue()


def _submit_image(app, data: bytes, gt: dict, filename: str, key: str):  # type: ignore[no-untyped-def]
    sha = hashlib.sha256(data).hexdigest()
    (app.ctx.fixture_dir / f"{sha}.json").write_text(json.dumps(gt, ensure_ascii=False), encoding="utf-8")
    return app.ctx.intake.submit(app.a.scope, filename, io.BytesIO(data), key, {"fields": []})


def _job(app, job_id: str) -> Job:  # type: ignore[no-untyped-def]
    with app.ctx.db.tenant_session(app.a.scope) as s:
        return s.execute(select(Job).where(Job.id == job_id)).scalar_one()


def _result(app, job_id: str, node: str) -> dict:  # type: ignore[no-untyped-def]
    with app.ctx.db.tenant_session(app.a.scope) as s:
        items = (
            s.execute(
                select(WorkItem).where(
                    WorkItem.job_id == job_id,
                    WorkItem.node_id == node,
                    WorkItem.status.in_(("succeeded", "partial")),
                )
            )
            .scalars()
            .all()
        )
        return dict(items[-1].result)


# ------------------------------------------------------------------ FR-02.1 formats


@pytest.mark.parametrize(
    "fmt,ext,media",
    [
        ("PNG", "png", "image/png"),
        ("JPEG", "jpg", "image/jpeg"),
        ("WEBP", "webp", "image/webp"),
        ("BMP", "bmp", "image/bmp"),
        ("TIFF", "tif", "image/tiff"),
    ],
)
def test_raster_formats_validate_and_run_end_to_end(app, fmt, ext, media) -> None:  # type: ignore[no-untyped-def]
    doc = generate(31, pages=1)
    data = _encode([_pdf_page_image(doc)], fmt)
    assert validate_media(f"x.{ext}", data[:32]) == media
    res = _submit_image(app, data, doc.ground_truth, f"scan.{ext}", f"fmt-{ext}")
    app.ctx.runner().run_until_idle()
    assert _job(app, res.job_id).status == "succeeded"
    render = _result(app, res.job_id, "render")
    p = render["pages"][0]
    assert p["dpi"] is None and p["decode"]["format"] in {fmt, "JPEG"} and p["content_class"] == "content"


def test_multipage_tiff_keeps_every_frame(app) -> None:  # type: ignore[no-untyped-def]
    doc = generate(32, pages=3)
    data = _encode([_pdf_page_image(doc, i) for i in range(3)], "TIFF")
    res = _submit_image(app, data, doc.ground_truth, "multi.tiff", "tiff3")
    app.ctx.runner().run_until_idle()
    insp = _result(app, res.job_id, "inspect")
    assert insp["page_count"] == 3 and [p["page_number"] for p in insp["pages"]] == [1, 2, 3]
    assert _job(app, res.job_id).status == "succeeded"


@pytest.mark.parametrize(
    "name,head",
    [
        ("x.webp", b"RIFF\x00\x00\x00\x00WAVE" + b"\x00" * 20),
        ("x.bmp", b"BMxx" + b"\x00" * 28),
        ("x.heic", b"\x00\x00\x00\x18ftypheic" + b"\x00" * 16),
    ],
)
def test_spoofed_or_unsupported_media_rejected(name, head) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(MediaRejected):
        validate_media(name, head)


def test_encrypted_pdf_password_required_detail_not_echoed(tmp_path: Path) -> None:
    from omniocr.data_factory.synth import encrypted_pdf

    p = tmp_path / "e.pdf"
    p.write_bytes(encrypted_pdf(3))
    with pytest.raises(SandboxError) as exc:
        run_worker(["inspect", str(p), "application/pdf"])
    assert exc.value.code == "PASSWORD_REQUIRED" and "password" not in exc.value.detail.lower()


def test_damaged_pdf_recovers_locally_and_never_drops_pages(tmp_path: Path) -> None:
    doc = generate(33, pages=3)
    blob = doc.pdf
    cut = blob.rfind(b"xref")
    p = tmp_path / "d.pdf"
    p.write_bytes(blob[:cut])  # lost xref/trailer: pdfium rebuilds from objects
    info = run_worker(["inspect", str(p), "application/pdf"])
    assert info["page_count"] == 3
    assert [x["index"] for x in info["pages"]] == [0, 1, 2]


# ------------------------------------------------------------------ FR-02.2 classification


def test_classifier_rules() -> None:
    native = classify(PageFeatures(500, 20, 0, 0.0, 0.0))
    scanned = classify(PageFeatures(0, 0, 0, 0.95, 0.0))
    ocr_layer = classify(PageFeatures(400, 0, 30, 0.97, 0.0))
    garbled = classify(PageFeatures(300, 10, 0, 0.0, 0.6))
    blank = classify(PageFeatures(0, 0, 0, 0.0, 0.0))
    assert (native.page_class, native.text_layer_trust) == ("native", "trusted")
    assert scanned.page_class == "scanned"
    assert ocr_layer.page_class == "hybrid" and ocr_layer.text_layer_trust == "untrusted"
    assert garbled.page_class == "unknown" and "garbled_unicode_mapping" in garbled.reasons
    assert blank.page_class == "unknown"
    assert garbled_ratio("ok \ufffd\ue000") == pytest.approx(2 / 4)


def _hybrid_pdf(tmp: Path) -> Path:
    img = tmp / "scan.png"
    Image.fromarray(fx.text_page(600, 800, seed=4).image).save(img)
    p = tmp / "h.pdf"
    c = canvas.Canvas(str(p), pagesize=(600, 800))
    c.drawImage(str(img), 0, 0, 600, 800)
    t = c.beginText(60, 700)
    t.setTextRenderMode(3)
    t.textLine("invisible ocr layer 12.50")
    c.drawText(t)
    c.showPage()
    c.drawImage(str(img), 0, 0, 600, 800)
    c.showPage()
    c.save()
    return p


def test_worker_classifies_hybrid_and_scanned_pages(tmp_path: Path) -> None:
    info = run_worker(["inspect", str(_hybrid_pdf(tmp_path)), "application/pdf"])
    classes = [p["page_class"] for p in info["pages"]]
    assert classes == ["hybrid", "scanned"]
    assert "invisible_text_layer" in info["pages"][0]["class_reasons"]


def test_vector_outline_text_is_not_trusted_as_native(tmp_path: Path) -> None:
    """Glyphs drawn as outlines have no text objects: the page must be OCRed, not 'native'."""
    p = tmp_path / "outline.pdf"
    c = canvas.Canvas(str(p), pagesize=(400, 300))
    for i in range(40):  # letter-like strokes, no text operators
        x = 40 + (i % 20) * 16
        y = 220 - (i // 20) * 40
        path = c.beginPath()
        path.moveTo(x, y)
        path.lineTo(x + 6, y + 18)
        path.lineTo(x + 12, y)
        path.moveTo(x + 3, y + 8)
        path.lineTo(x + 9, y + 8)
        c.drawPath(path, stroke=1, fill=0)
    c.showPage()
    c.save()
    page = run_worker(["inspect", str(p), "application/pdf"])["pages"][0]
    assert page["page_class"] == "unknown" and page["text_layer_trust"] == "absent"
    assert "vector_only" in page["class_reasons"]


# ------------------------------------------------------------------ FR-02.3 geometry, labels, ROI


def _anchor_pdf(tmp: Path, rotate: int, crop: tuple[float, float, float, float] | None) -> tuple[Path, list]:
    p = tmp / f"a{rotate}.pdf"
    c = canvas.Canvas(str(p), pagesize=(400, 600))
    # reportlab swaps the MediaBox for 90/270, so anchors stay inside the 400×400 overlap
    pts = [(100.0, 340.0), (300.0, 300.0), (250.0, 120.0)]
    for x, y in pts:
        c.rect(x - 6, y - 6, 12, 12, stroke=0, fill=1)
    if crop:
        c.setCropBox(crop)
    c.setPageRotation(rotate)
    c.showPage()
    c.save()
    return p, pts


@pytest.mark.parametrize("rotate", [0, 90, 180, 270])
@pytest.mark.parametrize("crop", [None, (50.0, 80.0, 380.0, 390.0)])
def test_page_to_px_hits_independent_anchors(tmp_path: Path, rotate: int, crop) -> None:  # type: ignore[no-untyped-def]
    src, pts = _anchor_pdf(tmp_path, rotate, crop)
    out = tmp_path / "r.png"
    meta = run_worker(["render", str(src), "application/pdf", "0", "144", "25000000", str(out)])
    img = cv2.imread(str(out))
    m = np.array(meta["page_to_px"])
    expected = []
    for x, y in pts:
        v = m @ np.array([x, y, 1.0])
        expected.append((v[0] / v[2], v[1] / v[2]))
    found = fx.find_squares(img, scale=1.0)
    assert len(found) == 3 and fx.match(found, expected) <= 1.5, (found, expected)
    assert meta["rotation"] == rotate and (crop is None or meta["cropbox"] == list(crop))


def test_page_identity_and_printed_label_are_independent(tmp_path: Path) -> None:
    p = tmp_path / "l.pdf"
    c = canvas.Canvas(str(p), pagesize=(300, 300))
    for i in range(3):
        c.drawString(40, 150, f"page {i}")
        c.showPage()
    c.save()
    info = run_worker(["inspect", str(p), "application/pdf"])
    assert [(x["index"], x["page_number"], x["printed_label"]) for x in info["pages"]] == [
        (0, 1, None),
        (1, 2, None),
        (2, 3, None),
    ]


def test_roi_rerender_at_high_dpi_maps_back(tmp_path: Path) -> None:
    src, pts = _anchor_pdf(tmp_path, 0, None)
    base = tmp_path / "b.png"
    run_worker(["render", str(src), "application/pdf", "0", "150", "25000000", str(base)])
    x, y = pts[1]
    s = 150 / 72
    box = [x * s - 40, (600 - y) * s - 40, x * s + 40, (600 - y) * s + 40]
    out = tmp_path / "roi.png"
    meta = run_worker(["roi", str(src), "0", "150", "450", *[str(v) for v in box], "25000000", str(out)])
    roi = cv2.imread(str(out))
    assert abs(roi.shape[1] - 80 * 3) <= 3 and meta["dpi"] == 450
    [(cx, cy)] = fx.find_squares(roi, scale=3 * s * 12 / 24)
    back = np.array(meta["roi_to_base"]) @ np.array([cx, cy, 1.0])
    assert abs(back[0] - x * s) < 1.5 and abs(back[1] - (600 - y) * s) < 1.5


def test_roi_respects_pixel_budget(tmp_path: Path) -> None:
    src, _ = _anchor_pdf(tmp_path, 0, None)
    with pytest.raises(SandboxError) as exc:
        run_worker(
            ["roi", str(src), "0", "150", "600", "0", "0", "800", "1200", "1000000", str(tmp_path / "x.png")]
        )
    assert exc.value.code == "PIXEL_BUDGET_EXCEEDED"


def test_pixel_budget_downsamples_and_records(tmp_path: Path) -> None:
    src, _ = _anchor_pdf(tmp_path, 0, None)
    meta = run_worker(["render", str(src), "application/pdf", "0", "300", "2000000", str(tmp_path / "o.png")])
    assert (
        meta["downsampled"] is True
        and meta["dpi"] < 300
        and meta["width_px"] * meta["height_px"] <= 2_000_000
    )


# ------------------------------------------------------------------ FR-02.4 checkpoint / blank pages


def test_render_checkpoint_resume_does_not_rerender_done_pages(app, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    import omniocr.pipeline.runner as runner_mod

    calls: list[str] = []
    real = runner_mod.run_worker
    state = {"tripped": False}

    def flaky(args, limits=None):  # type: ignore[no-untyped-def]
        if args[0] == "render":
            calls.append(args[3])
            if args[3] == "1" and not state["tripped"]:
                state["tripped"] = True
                raise runner_mod.StageFailure("TRANSIENT_IO", "simulated")
        return real(args, limits)

    monkeypatch.setattr(runner_mod, "run_worker", flaky)
    res = app.submit(generate(34, pages=3), "ckpt")
    import time

    for _ in range(6):
        app.ctx.runner().run_until_idle()
        if _job(app, res.job_id).status in {"succeeded", "partial", "failed"}:
            break
        time.sleep(0.3)
    assert _job(app, res.job_id).status == "succeeded"
    assert calls.count("0") == 1 and calls.count("1") == 2 and calls.count("2") == 1
    render = _result(app, res.job_id, "render")
    assert [p["checkpoint"] for p in render["pages"]] == ["reused", "fresh", "fresh"]
    with app.ctx.db.tenant_session(app.a.scope) as s:
        rows = s.execute(select(PageRow).where(PageRow.job_id == res.job_id)).scalars().all()
        assert all(r.checkpointed_at is not None and r.content_class == "content" for r in rows)


def _with_limits(app, **limits):  # type: ignore[no-untyped-def]
    prof = app.ctx.profile
    app.ctx.profile = prof.model_copy(update={"limits": prof.limits.model_copy(update=limits)})
    app.ctx.intake.profile = app.ctx.profile  # limits are pinned per job at intake


def test_page_limit_fails_job_explicitly(app) -> None:  # type: ignore[no-untyped-def]
    _with_limits(app, max_pages=2)
    res = app.submit(generate(36, pages=3), "too-many")
    app.ctx.runner().run_until_idle()
    job = _job(app, res.job_id)
    assert job.status == "failed" and job.error_code == "TOO_MANY_PAGES"


@pytest.mark.parametrize(
    "limits,reason",
    [
        ({"max_document_pixels": 3_900_000}, "DOCUMENT_PIXEL_BUDGET_EXCEEDED"),
        ({"max_render_seconds": 1e-9}, "RENDER_TIME_BUDGET_EXCEEDED"),
    ],
)
def test_document_budgets_fail_remaining_pages_visibly(app, limits, reason) -> None:  # type: ignore[no-untyped-def]
    _with_limits(app, **limits)
    res = app.submit(generate(37, pages=3), f"budget-{reason}")
    app.ctx.runner().run_until_idle()
    assert _job(app, res.job_id).status == "partial"
    render = _result(app, res.job_id, "render")
    assert [p["index"] for p in render["pages"]] == [0, 1, 2]  # nothing silently dropped
    assert not render["pages"][0].get("failed")
    assert [p.get("reason") for p in render["pages"][1:]] == [reason, reason]
    with app.ctx.db.tenant_session(app.a.scope) as s:
        rows = {
            r.page_index: r for r in s.execute(select(PageRow).where(PageRow.job_id == res.job_id)).scalars()
        }
        assert rows[1].outcome == "failed" and rows[1].failure_reason == reason


def test_blank_page_is_kept_and_classified(app) -> None:  # type: ignore[no-untyped-def]
    doc = generate(35, pages=1)
    blank = Image.new("RGB", _pdf_page_image(doc).size, "white")
    data = _encode([_pdf_page_image(doc), blank], "TIFF")
    gt = dict(doc.ground_truth)
    gt["pages"] = [*doc.ground_truth["pages"], {**doc.ground_truth["pages"][0], "lines": []}]
    res = _submit_image(app, data, gt, "with-blank.tiff", "blank")
    app.ctx.runner().run_until_idle()
    render = _result(app, res.job_id, "render")
    assert [p["content_class"] for p in render["pages"]] == ["content", "blank"]
    assert _job(app, res.job_id).status in {"succeeded", "partial"}


# ------------------------------------------------------------------ FR-02.5 searchable PDF


def test_searchable_pdf_keeps_visual_layer_and_aligns_hidden_text(app) -> None:  # type: ignore[no-untyped-def]
    from omniocr.exports.service import ExportService

    generated = generate(36, pages=1)
    frame = _pdf_page_image(generated)
    dimensions = generated.ground_truth["pages"][0]
    width, height = dimensions["width_pt"], dimensions["height_pt"]
    stream = io.BytesIO()
    pdf = canvas.Canvas(stream, pagesize=(width, height))
    pdf.drawInlineImage(frame, 0, 0, width=width, height=height)
    pdf.showPage()
    pdf.save()
    doc = SynthDoc(stream.getvalue(), generated.ground_truth)
    res = app.submit(doc, "spdf")
    app.ctx.runner().run_until_idle()
    svc = ExportService(app.ctx.db, app.ctx.store)
    row = svc.create(app.a.scope, res.document_id, "searchable_pdf")
    assert row.manifest["text_layer"]["placed"] > 0
    assert row.manifest["text_layer"]["preserved"] == 0
    with app.ctx.db.tenant_session(app.a.scope) as s:
        from omniocr.storage.repo import Repo

        _, data = app.ctx.store.read(Repo(s, app.a.scope), row.artifact_id)
    out = pdfium.PdfDocument(data)
    orig = pdfium.PdfDocument(doc.pdf)
    a = np.asarray(out[0].render(scale=1).to_pil().convert("L"), dtype=int)
    b = np.asarray(orig[0].render(scale=1).to_pil().convert("L"), dtype=int)
    assert a.shape == b.shape and int(np.abs(a - b).max()) <= 2  # visual layer unchanged
    tp = out[0].get_textpage()
    text = tp.get_text_range()
    gpage = doc.ground_truth["pages"][0]
    line = gpage["lines"][0]
    assert line["text"].split()[0] in text
    # alignment: some hidden-text rectangle overlaps the ground-truth line box (PDF space, origin bottom-left)
    x0, y0, x1, y1 = line["bbox_pt"]
    H = float(gpage["height_pt"])
    want = (x0, H - y1, x1, H - y0)

    def iou(a, b):  # type: ignore[no-untyped-def]
        ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
        iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
        u = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - ix * iy
        return ix * iy / u if u else 0.0

    rects = [tp.get_rect(i) for i in range(tp.count_rects())]
    assert max(iou(r, want) for r in rects) > 0.5


def test_signed_pdf_export_warns_and_never_overwrites(tmp_path: Path) -> None:
    doc = generate(37, pages=1)
    signed = doc.pdf.replace(b"%%EOF", b"% /ByteRange [0 0 0 0] /Type /Sig\n%%EOF")
    src = tmp_path / "s.pdf"
    src.write_bytes(signed)
    spec = tmp_path / "spec.json"
    spec.write_text(
        json.dumps(
            {
                "pages": [
                    {
                        "index": 0,
                        "width_px": 100,
                        "height_px": 100,
                        "page_to_px": None,
                        "words": [{"text": "x", "polygon": None}],
                    }
                ]
            }
        )
    )
    meta = run_worker(["searchable", str(src), "application/pdf", str(spec), str(tmp_path / "o.pdf")])
    assert "derived_file_signature_not_preserved" in meta["warnings"]
    assert meta["placed"] == 0 and meta["skipped_without_bbox"] == 1
    assert src.read_bytes() == signed


def test_pdf_text_must_paint_a_visible_channel(tmp_path: Path) -> None:
    path = tmp_path / "paint.pdf"
    doc = canvas.Canvas(str(path), pagesize=(612, 792))
    # Mode, fill opacity, stroke opacity, whether the second amount is painted.
    cases = [
        (0, 0, 1, False),
        (1, 1, 0, False),
        (2, 0, 0, False),
        (2, 0, 1, True),
        (2, 1, 0, True),
        (3, 1, 1, False),
        (4, 0, 1, False),
        (5, 1, 0, False),
        (6, 0, 1, True),
        (7, 1, 1, False),
    ]
    for mode, fill, stroke, _ in cases:
        doc.setFont("Helvetica", 28)
        doc.drawString(58, 690, "TOTAL 128.50")
        doc.setFillAlpha(fill)
        doc.setStrokeAlpha(stroke)
        doc.drawString(58, 550, "TOTAL 9128.50", mode=mode)
        doc.showPage()
    doc.save()
    pages = run_worker(["inspect", str(path), "application/pdf"])["pages"]
    assert len(pages) == len(cases)
    for page, case in zip(pages, cases, strict=True):
        painted = case[-1]
        assert page["text_layer_trust"] == ("trusted" if painted else "untrusted"), case
        assert page["features"]["visible_text_objects"] == (2 if painted else 1), case
        if not painted:
            assert "invisible_text_layer" in page["class_reasons"]


@pytest.mark.parametrize("action", ["inspect", "acroform"])
def test_pdf_metadata_worker_skips_bitmap_dependencies(tmp_path: Path, action: str) -> None:
    pdf = tmp_path / "sample.pdf"
    pdf.write_bytes(generate(5000).pdf)
    script = """
import runpy, sys
try:
    runpy.run_module("omniocr.intake.sandbox_worker", run_name="__main__")
finally:
    assert not {"PIL.Image", "numpy", "cv2"}.intersection(sys.modules)
"""
    args = [action, str(pdf)]
    if action == "inspect":
        args.append("application/pdf")
    result = subprocess.run(
        [sys.executable, "-I", "-c", script, *args], capture_output=True, timeout=15, check=True
    )
    payload = json.loads(result.stdout)
    if action == "inspect":
        assert "text_layer_trust" in payload["pages"][0]
    else:
        assert payload == {"ok": True, "fields": []}


def test_pdf_inspection_does_not_load_opencv(tmp_path: Path) -> None:
    pdf = tmp_path / "sample.pdf"
    pdf.write_bytes(generate(5000).pdf)
    script = """
import sys
sys.modules["cv2"] = None
from omniocr.intake.sandbox_worker import main
raise SystemExit(main(["inspect", sys.argv[1], "application/pdf"]))
"""
    result = subprocess.run(
        [sys.executable, "-I", "-c", script, str(pdf)], capture_output=True, timeout=15, check=True
    )
    assert "text_layer_trust" in json.loads(result.stdout)["pages"][0]


@pytest.mark.parametrize(
    "budget,expected", [(2_000_000, 207), (246_800, 72), (240_000, 72), (239_999, 71), (60_000, 36)]
)
def test_render_uses_highest_fitting_integer_dpi(tmp_path: Path, budget: int, expected: int) -> None:
    src, _ = _anchor_pdf(tmp_path, 0, None)
    out = tmp_path / "best.png"
    meta = run_worker(["render", str(src), "application/pdf", "0", "300", str(budget), str(out)])
    assert meta["dpi"] == expected
    with Image.open(out) as image:
        assert image.width * image.height <= budget
        assert image.size == (meta["width_px"], meta["height_px"])


def test_render_refuses_page_below_minimum_dpi(tmp_path: Path) -> None:
    src, _ = _anchor_pdf(tmp_path, 0, None)
    out = tmp_path / "too-large.png"
    with pytest.raises(SandboxError) as exc:
        run_worker(["render", str(src), "application/pdf", "0", "36", "59999", str(out)])
    assert exc.value.code == "PIXEL_BUDGET_EXCEEDED"
    assert not out.exists()


def test_document_too_small_for_any_page(app) -> None:  # type: ignore[no-untyped-def]
    _with_limits(app, max_document_pixels=1)
    res = app.submit(generate(37, pages=2), "impossible-document")
    app.ctx.runner().run_until_idle()
    job = _job(app, res.job_id)
    assert job.status == "failed" and job.error_code == "DOCUMENT_PIXEL_BUDGET_EXCEEDED"


def test_document_remaining_pixels_limit_the_next_render(app) -> None:  # type: ignore[no-untyped-def]
    _with_limits(app, max_document_pixels=5_000_000)
    res = app.submit(generate(37, pages=3), "remaining-pixels")
    app.ctx.runner().run_until_idle()
    assert _job(app, res.job_id).status == "partial"
    pages = _result(app, res.job_id, "render")["pages"]
    assert pages[0]["dpi"] == 200
    assert 36 <= pages[1]["dpi"] < 200 and pages[1]["downsampled"]
    assert sum(p["width_px"] * p["height_px"] for p in pages[:2]) <= 5_000_000
    assert pages[2]["reason"] == "DOCUMENT_PIXEL_BUDGET_EXCEEDED"


def test_roi_budget_accounts_for_fractional_page_edges(tmp_path: Path) -> None:
    pdf = tmp_path / "fraction.pdf"
    c = canvas.Canvas(str(pdf), pagesize=(400.1, 600.1))
    c.showPage()
    c.save()
    out = tmp_path / "roi.png"
    with pytest.raises(SandboxError) as exc:
        run_worker(["roi", str(pdf), "0", "72", "72", "0", "0", "401", "601", "240200", str(out)])
    assert exc.value.code == "PIXEL_BUDGET_EXCEEDED"
    assert not out.exists()


def test_tiff_oversized_frame_does_not_hide_smaller_pages(app) -> None:  # type: ignore[no-untyped-def]
    _with_limits(app, max_pixels=100_000)
    data = _encode([Image.new("RGB", size, "white") for size in [(320, 200), (500, 500), (250, 300)]], "TIFF")
    res = _submit_image(app, data, generate(37, pages=3).ground_truth, "mixed.tiff", "mixed-frame-budget")
    app.ctx.runner().run_until_idle()
    assert _job(app, res.job_id).status == "partial"
    inspected = _result(app, res.job_id, "inspect")["pages"]
    assert inspected[1]["reason"] == "IMAGE_TOO_LARGE"
    pages = _result(app, res.job_id, "render")["pages"]
    assert [p.get("reason") for p in pages] == [None, "IMAGE_TOO_LARGE", None]
    assert [p["width_px"] for p in (pages[0], pages[2])] == [320, 250]


def test_partial_raster_exports_pin_page_issues_and_do_not_redecode_oversized_frames(app) -> None:  # type: ignore[no-untyped-def]
    import zipfile

    import openpyxl

    from omniocr.exports.service import ExportError, ExportService, verify_zip

    _with_limits(app, max_pixels=100_000)
    data = _encode([Image.new("RGB", size, "white") for size in [(320, 200), (500, 500), (250, 300)]], "TIFF")
    res = _submit_image(app, data, generate(37, pages=3).ground_truth, "mixed.tiff", "mixed-export")
    app.ctx.runner().run_until_idle()
    svc = ExportService(app.ctx.db, app.ctx.store)
    scope = app.a.scope
    with pytest.raises(ExportError) as exc:
        svc.create(scope, res.document_id, "searchable_pdf")
    assert exc.value.code == "RASTER_PAGE_LIMIT"
    archive = svc.batch(scope, [res.job_id], "xlsx", workbook_locale="zh-CN")
    entry = verify_zip(archive)["files"][0]
    assert entry["page_issues"] == [{"page_number": 2, "outcome": "failed", "reason": "IMAGE_TOO_LARGE"}]
    with zipfile.ZipFile(io.BytesIO(archive)) as z:
        report = openpyxl.load_workbook(io.BytesIO(z.read("summary.xlsx")))
        assert report["异常页面"]["E2"].value == "2"
        single = openpyxl.load_workbook(io.BytesIO(z.read(entry["path"])))
        assert single["page_issues"]["C2"].value == "IMAGE_TOO_LARGE"

    from omniocr.storage.models import ExportRow

    with app.ctx.db.tenant_session(scope) as session:
        legacy = session.get(ExportRow, entry["export_id"])
        assert legacy and legacy.format == "xlsx"
        legacy.manifest = {k: v for k, v in legacy.manifest.items() if k != "page_issues"}
    cached = svc.batch(scope, [res.job_id], "xlsx")
    assert verify_zip(cached)["files"][0] == entry
    bad = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(cached)) as src, zipfile.ZipFile(bad, "w") as dst:
        metadata = json.loads(src.read("manifest.json"))
        metadata["files"][0]["page_issues"][0]["page_number"] = 0
        dst.writestr("manifest.json", json.dumps(metadata))
        dst.writestr(entry["path"], src.read(entry["path"]))
    with pytest.raises(ExportError, match="invalid page issue"):
        verify_zip(bad.getvalue())


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_pdf_analysis_reads_original_bgr_pixels_without_rgb_roundtrip(tmp_path, monkeypatch, turn):
    from omniocr.intake import sandbox_worker as worker

    pdf, png = tmp_path / "colours.pdf", tmp_path / "render.png"
    doc = canvas.Canvas(str(pdf), pagesize=(117, 75))
    doc.setFillColorRGB(1, 0, 0)
    doc.rect(5, 5, 45, 45, fill=1)
    doc.setFillColorRGB(0, 0, 1)
    doc.rect(55, 10, 50, 20, fill=1)
    doc.showPage()
    doc.save()
    observed = []
    original = worker._content

    def inspect_pixels(bgr):
        assert not bgr.flags.writeable
        observed.append(bgr.copy())
        return original(bgr)

    monkeypatch.setattr(worker, "_content", inspect_pixels)
    assert worker.render(str(pdf), "application/pdf", 0, 72, 200_000, str(png), turn=turn) == 0
    assert len(observed) == 1
    assert np.array_equal(observed[0], cv2.imread(str(png)))
    assert np.any(np.all(observed[0] == (0, 0, 255), axis=-1))
    assert np.any(np.all(observed[0] == (255, 0, 0), axis=-1))


@pytest.mark.parametrize("action", ["roi", "roi_pixel_turn", "searchable"])
def test_pdf_region_and_export_imports(tmp_path: Path, action: str) -> None:
    pdf = tmp_path / "sample.pdf"
    pdf.write_bytes(generate(5000, pages=1).pdf)
    script = """
import runpy, sys
try:
    runpy.run_module("omniocr.intake.sandbox_worker", run_name="__main__")
finally:
    assert "cv2" not in sys.modules
    if sys.argv[1] != "searchable":
        assert "numpy" not in sys.modules
"""
    out = tmp_path / ("out.pdf" if action == "searchable" else "region.png")
    if action == "searchable":
        spec = tmp_path / "spec.json"
        spec.write_text(
            json.dumps(
                {"pages": [{"index": 0, "page_to_px": [[1, 0, 0], [0, -1, 800], [0, 0, 1]], "words": []}]}
            )
        )
        args = ["application/pdf", str(spec)]
    else:
        args = ["0", "200", "400", "20", "30", "220", "130", "100000"]
    cmd = [sys.executable, "-I", "-c", script, action, str(pdf), *args, str(out)]
    if action == "roi_pixel_turn":
        cmd.append("90")
    result = subprocess.run(cmd, capture_output=True, timeout=15, check=True)
    meta = json.loads(result.stdout)
    assert meta["ok"]
    if action == "searchable":
        assert out.read_bytes().startswith(b"%PDF")
    else:
        assert meta["roi_to_base"] == [[0.5, 0, 20], [0, 0.5, 30], [0, 0, 1]]
        with Image.open(out) as patch:
            assert patch.size == (meta["width_px"], meta["height_px"])
            assert abs(patch.width - 400) <= 1 and abs(patch.height - 200) <= 1
