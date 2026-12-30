"""Structure/region/control operators: positive, negative, combined, unrecoverable."""

from __future__ import annotations

import cv2
import numpy as np
import pytest

from omniocr.cv import fixtures as fx
from omniocr.cv import structure as st


@pytest.fixture(scope="module")
def page() -> np.ndarray:
    return fx.text_page(seed=11).image


# ------------------------------------------------------------------ CV24 lined table


def test_cv24_positive_cells_and_rule_free_text_view():  # type: ignore[no-untyped-def]
    v = st.LinedTable().apply(fx.grid_table(rows=5, cols=4))
    assert len(v.annotations["cells"]) == 20 and v.annotations["spans"] == "unverified"
    tv = v.layers["text_without_rules"]
    assert (tv < 128).sum() > 200  # text kept, rules removed in the derived view only
    assert v.image is not None and (v.image > 0).sum() > 0


def test_cv24_negative_prose(page):  # type: ignore[no-untyped-def]
    assert not st.LinedTable().diagnose(page).triggered


def test_cv24_combined_table_noise_skew():  # type: ignore[no-untyped-def]
    deg, _ = fx.rotate_bound(fx.gauss_noise(fx.grid_table(), 6), 0.4)
    assert st.LinedTable().diagnose(deg).triggered


def test_cv24_unrecoverable_single_rule(page):  # type: ignore[no-untyped-def]
    img = page.copy()
    cv2.line(img, (20, 500), (780, 500), (0, 0, 0), 2)
    assert st.LinedTable().apply(img).skipped == "no_grid"


# ------------------------------------------------------------------ CV25 lineless table


def lineless(rows: int = 6) -> np.ndarray:
    img = np.full((60 * rows + 60, 760, 3), 255, np.uint8)
    for r in range(rows):
        for c, x in enumerate((30, 230, 420, 600)):
            cv2.putText(img, f"{r}{c}.75", (x, 60 + 60 * r), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 0, 0), 2)
    return img


def test_cv25_positive_rows_and_columns():  # type: ignore[no-untyped-def]
    v = st.LinelessTable().apply(lineless())
    cols = {c["col"] for c in v.annotations["cells"]}
    rows = {c["row"] for c in v.annotations["cells"]}
    assert cols == {0, 1, 2, 3} and len(rows) == 6 and v.annotations["fill_empty"] is False


def test_cv25_negative_prose(page):  # type: ignore[no-untyped-def]
    assert not st.LinelessTable().diagnose(page).triggered


def test_cv25_combined_with_noise():  # type: ignore[no-untyped-def]
    assert st.LinelessTable().diagnose(fx.gauss_noise(lineless(), 6)).triggered


def test_cv25_unrecoverable_spanning_cell_flagged():  # type: ignore[no-untyped-def]
    img = lineless()
    img[60 * 2 + 20 : 60 * 2 + 70] = 255
    cv2.putText(
        img, "merged header across columns", (30, 60 + 60 * 2), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 0, 0), 2
    )
    v = st.LinelessTable().apply(img)
    assert any(c["span_uncertain"] for c in v.annotations["cells"])


# ------------------------------------------------------------------ CV28 handwriting / signature


def test_cv28_positive_signature_roi_not_transcribed(page):  # type: ignore[no-untyped-def]
    v = st.HandwritingRoi().apply(fx.handwriting(page))
    a = v.annotations["rois"][0]
    assert a["transcription"] is None and a["authenticity"] == "not_assessed"


def test_cv28_negative_printed(page):  # type: ignore[no-untyped-def]
    assert not st.HandwritingRoi().diagnose(page).triggered


def test_cv28_combined_with_noise(page):  # type: ignore[no-untyped-def]
    assert st.HandwritingRoi().diagnose(fx.gauss_noise(fx.handwriting(page), 4)).triggered


def test_cv28_unrecoverable_grayscale_signature(page):  # type: ignore[no-untyped-def]
    g = cv2.cvtColor(fx.handwriting(page), cv2.COLOR_BGR2GRAY)
    assert st.HandwritingRoi().apply(g).skipped == "no_handwriting_candidate"


# ------------------------------------------------------------------ CV29 screen capture


def screen() -> np.ndarray:
    img = np.full((300, 500, 3), 30, np.uint8)
    for i, ln in enumerate(["def f(x):", "    return x  # keep", "print(f(1))"]):
        cv2.putText(img, ln, (10, 40 + 40 * i), cv2.FONT_HERSHEY_PLAIN, 1.5, (220, 220, 220), 1)
    return img


def test_cv29_positive_nearest_candidate_preserves_pixels():  # type: ignore[no-untyped-def]
    s = screen()
    v = st.ScreenCapture().apply(s)
    assert v.image is not None and np.array_equal(v.image[::2, ::2], s)


def test_cv29_negative_scanned_page(page):  # type: ignore[no-untyped-def]
    assert not st.ScreenCapture().diagnose(fx.gauss_noise(page, 5)).triggered


def test_cv29_combined_screen_photo_with_moire_not_screen():  # type: ignore[no-untyped-def]
    assert not st.ScreenCapture().diagnose(fx.moire(screen(), 2.5)).triggered


def test_cv29_unrecoverable_flat():  # type: ignore[no-untyped-def]
    assert st.ScreenCapture().apply(np.zeros((100, 100, 3), np.uint8)).skipped == "flat_roi"


# ------------------------------------------------------------------ CV30 formula


def formula() -> np.ndarray:
    img = np.full((200, 500, 3), 255, np.uint8)
    cv2.putText(img, "E = mc", (40, 120), cv2.FONT_HERSHEY_SIMPLEX, 1.6, (0, 0, 0), 3)
    cv2.putText(img, "2", (228, 88), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 0, 0), 2)
    return img


def test_cv30_positive_superscript_roi():  # type: ignore[no-untyped-def]
    v = st.FormulaRoi().apply(formula())
    assert v.annotations["rois"] and v.annotations["structure"] == "2d_preserved"


def test_cv30_negative_plain_line():  # type: ignore[no-untyped-def]
    img = np.full((200, 500, 3), 255, np.uint8)
    cv2.putText(img, "E = MC", (40, 120), cv2.FONT_HERSHEY_SIMPLEX, 1.6, (0, 0, 0), 3)
    assert not st.FormulaRoi().diagnose(img).triggered


def test_cv30_combined_formula_noise():  # type: ignore[no-untyped-def]
    assert st.FormulaRoi().diagnose(fx.salt_pepper(formula(), 0.001)).triggered


def test_cv30_unrecoverable_blank():  # type: ignore[no-untyped-def]
    assert st.FormulaRoi().apply(np.full((100, 100, 3), 255, np.uint8)).skipped == "flat_roi"


# ------------------------------------------------------------------ CV31 occlusion


def test_cv31_positive_occluder_partial_no_fill(page):  # type: ignore[no-untyped-def]
    v = st.Occlusion().apply(fx.occlude(page))
    assert (
        v.annotations["unreadable"]
        and v.annotations["completeness"] == "partial"
        and v.annotations["fill"] == "none"
    )


def test_cv31_negative_complete(page):  # type: ignore[no-untyped-def]
    assert not st.Occlusion().diagnose(page).triggered


def test_cv31_combined_truncated_edge(page):  # type: ignore[no-untyped-def]
    cut = np.ascontiguousarray(fx.occlude(page)[:, 100:])
    v = st.Occlusion().apply(cut)
    assert "left" in v.annotations["truncated_edges"] and v.annotations["unreadable"]


def test_cv31_unrecoverable_flat():  # type: ignore[no-untyped-def]
    assert st.Occlusion().apply(np.full((80, 80, 3), 200, np.uint8)).skipped == "flat_roi"


# ------------------------------------------------------------------ CV36 page content


def test_cv36_blank_sparse_content(page):  # type: ignore[no-untyped-def]
    op = st.PageContent()
    assert op.classify(np.full((800, 600, 3), 255, np.uint8))[0] == "blank"
    sparse = np.full((800, 600, 3), 255, np.uint8)
    cv2.putText(sparse, "3", (290, 780), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 0), 1)
    assert op.classify(sparse)[0] == "sparse"  # a page number alone is not blank
    stamp_only = fx.stamp(np.full((800, 600, 3), 255, np.uint8))
    assert op.classify(stamp_only)[0] in {"sparse", "content"}
    assert op.classify(page)[0] == "content"


def test_cv36_scanner_noise_blank_is_still_blank():  # type: ignore[no-untyped-def]
    noisy = fx.gauss_noise(np.full((400, 300, 3), 250, np.uint8), 3)
    assert st.PageContent().classify(noisy)[0] == "blank"


def test_cv36_transparent_page_blank():  # type: ignore[no-untyped-def]
    rgba = np.zeros((50, 50, 4), np.uint8)
    assert st.PageContent().classify(rgba)[0] == "blank"


def test_cv36_near_duplicates_diagnosed_not_removed(page):  # type: ignore[no-untyped-def]
    pages = [page, fx.gauss_noise(page, 4), fx.text_page(seed=12).image]
    dups = st.PageContent.near_duplicates(pages)
    assert [(a, b) for a, b, _ in dups] == [(0, 1)]
    assert len(pages) == 3


# ------------------------------------------------------------------ CV37 ROI guard


@pytest.mark.parametrize(
    "roi,reason",
    [
        (np.zeros((1, 1, 3), np.uint8), "roi_too_small"),
        (np.full((40, 40, 3), 77, np.uint8), "flat_roi"),
        (np.full((40, 40), np.nan, np.float32), "non_finite_pixels"),
        (np.zeros((40, 40, 2), np.uint8), "unsupported_shape"),
    ],
)
def test_cv37_invalid_rois_skip_with_reason(roi, reason):  # type: ignore[no-untyped-def]
    d = st.RoiGuard().diagnose(roi)
    assert d.triggered and d.reason == reason and d.metrics == {"score": None}


def test_cv37_transparent_roi():  # type: ignore[no-untyped-def]
    rgba = np.zeros((40, 40, 4), np.uint8)
    rgba[:, :, :3] = np.arange(40, dtype=np.uint8)[None, :, None]
    assert st.RoiGuard().apply(rgba).skipped == "fully_transparent"


def test_cv37_valid_roi_passes(page):  # type: ignore[no-untyped-def]
    assert st.RoiGuard().apply(page).annotations["guard"] == "pass"


# ------------------------------------------------------------------ CV41 strike / annotations


def test_cv41_positive_strike_layer_conflict(page):  # type: ignore[no-untyped-def]
    boxes = fx.text_page(seed=11).boxes
    v = st.StrikeAnnotations().apply(fx.strike(page, boxes[2:3]))
    assert v.annotations["strikes"] and v.annotations["effective_version"] is None
    assert v.annotations["status"] == "conflict_unresolved"


def test_cv41_negative_underline_is_not_strike(page):  # type: ignore[no-untyped-def]
    img = page.copy()
    x0, y0, x1, y1 = fx.text_page(seed=11).boxes[2]
    cv2.line(img, (x0, y1 + 6), (x1, y1 + 6), (0, 0, 0), 2)
    assert st.StrikeAnnotations().strikes(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)) == []


def test_cv41_combined_strike_and_handwriting(page):  # type: ignore[no-untyped-def]
    boxes = fx.text_page(seed=11).boxes
    v = st.StrikeAnnotations().apply(fx.handwriting(fx.strike(page, boxes[1:2])))
    assert v.annotations["strikes"] and v.annotations["handwriting"]


def test_cv41_unrecoverable_clean(page):  # type: ignore[no-untyped-def]
    assert st.StrikeAnnotations().apply(page).skipped == "no_amendments"


# ------------------------------------------------------------------ CV42 form controls


def test_cv42_positive_states_and_labels():  # type: ignore[no-untyped-def]
    img, _ = fx.checkboxes([True, False, None])
    c = st.FormControls().apply(img).annotations["controls"]
    states = [x["state"] for x in c]
    assert len(c) == 3 and states[:2] == ["checked", "unchecked"]
    assert states[2] in {
        "checked",
        "unknown",
    }  # a solid bar is an indeterminate-looking mark, never "unchecked"
    assert all(x["label_box"] is not None for x in c)


def test_cv42_negative_prose(page):  # type: ignore[no-untyped-def]
    assert not st.FormControls().diagnose(page).triggered


def test_cv42_combined_noise():  # type: ignore[no-untyped-def]
    img, _ = fx.checkboxes([True, False])
    c = st.FormControls().apply(fx.gauss_noise(img, 6)).annotations["controls"]
    assert [x["state"] for x in c] == ["checked", "unchecked"]


def test_cv42_unrecoverable_faint_mark_unknown():  # type: ignore[no-untyped-def]
    img, boxes = fx.checkboxes([False])
    x0, y0, _, _ = boxes[0]
    img[y0 + 12 : y0 + 18, x0 + 12 : x0 + 18] = 0
    c = st.FormControls().apply(img).annotations["controls"]
    assert c[0]["state"] == "unknown"


def test_cv24_tight_crop_preserves_tall_digit_strokes():
    # With a tight crop a digit's stem can easily exceed the morphology kernel (height / 15).
    image = np.full((200, 400), 255, dtype=np.uint8)
    for x in (10, 200, 390):
        cv2.line(image, (x, 8), (x, 192), 0, 2)
    for y in (8, 100, 192):
        cv2.line(image, (10, y), (390, y), 0, 2)
    cv2.line(image, (50, 32), (50, 65), 0, 3)
    original = image.copy()
    layer = st.LinedTable().apply(image).layers["text_without_rules"]
    assert np.array_equal(layer[20:80, 30:70], original[20:80, 30:70])
    assert layer[37, 200] == 255 and np.array_equal(image, original)


def test_noisy_thumbnail_counts_only_connected_ink_with_three_or_more_pixels():
    page = np.full((1000, 800), 255, dtype=np.uint8)
    page[::4, ::4] = 0
    # Single specks and pairs remain part of ink density but not component count.
    page[:100:4, 1] = 0
    page[:40:4, 2] = 0
    classification, metrics = st.PageContent().classify(page)
    assert classification == "content"
    assert metrics == {"ink": (50_000 + 25 + 10) / page.size, "components": 10.0}


def test_thumbnail_levels_match_linear_percentiles():
    rng = np.random.default_rng(257)
    for size in (1, 2, 3, 7, 12, 499, 500, 501, 999, 1000, 1001, 1002, 2001, 65536, 1200 * 1200):
        for values in (
            rng.integers(0, 256, size, dtype=np.uint8),
            rng.choice(np.array([0, 11, 218, 255], dtype=np.uint8), size),
        ):
            gray = values.reshape(1200, 1200) if size == 1200 * 1200 else values[:, None]
            for view in (gray, gray[::-1]):
                expected = np.percentile(view, [0.1, 50, 99.9])
                np.testing.assert_array_equal(st.thumbnail_levels(view), expected)


def test_page_content_shares_levels_without_partitioning_pixels(monkeypatch):
    from omniocr.intake.sandbox_worker import _content

    gray = np.full((90, 100), 200, dtype=np.uint8)
    gray[:45] = 201
    gray[-2, :3] = 160
    gray[-1, :3] = 161
    # A half-integer median must keep exactly the three pixels strictly below 160.5.
    assert np.median(gray) == 200.5
    monkeypatch.setattr(np, "percentile", lambda *_: pytest.fail("full-array percentile"))
    kind, metrics = _content(gray)
    assert kind == "sparse" and metrics["components"] == 1 and metrics["ink"] == 3 / gray.size


@pytest.mark.parametrize("shape", [(31, 52), (91, 88, 3), (1900, 1300, 3)])
def test_worker_retains_original_content_decision_and_contrast(shape):
    from omniocr.cv.base import luma
    from omniocr.intake.sandbox_worker import CONTENT_SIDE, _content

    image = np.random.default_rng(259).integers(0, 256, shape, dtype=np.uint8)
    image.setflags(write=False)
    height, width = shape[:2]
    f = min(1.0, CONTENT_SIDE / max(height, width))
    view = (
        cv2.resize(image, (int(width * f), int(height * f)), interpolation=cv2.INTER_AREA) if f < 1 else image
    )
    gray = luma(view)
    expected, metrics = st.PageContent().classify(gray)
    lo, hi = np.percentile(gray, [0.1, 99.9])
    kind, actual = _content(image)
    assert kind == expected
    assert actual == {
        **metrics,
        "scale": f,
        "contrast": round(float(hi - lo), 2),
        "edge_variance": round(float(cv2.Laplacian(gray, cv2.CV_32F).var()), 2),
    }


def test_thumbnail_histogram_refuses_inexact_counts_and_non_gray_inputs():
    for view in (
        np.zeros((1, 1, 3), dtype=np.uint8),
        np.zeros((1, 1), dtype=np.uint16),
        np.broadcast_to(np.uint8(255), (4096, 4097)),
    ):
        with pytest.raises(ValueError):
            st.thumbnail_levels(view)
