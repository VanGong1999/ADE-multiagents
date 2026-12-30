"""Geometric operators: degraded positive, clean negative, combined, unrecoverable, back-mapping."""

from __future__ import annotations

import cv2
import numpy as np
import pytest

from omniocr.cv import fixtures as fx
from omniocr.cv import geometry_ops as geo
from omniocr.data_factory import synth
from omniocr.data_factory.dataset import _degrade
from omniocr.domain.geometry import TransformChain


@pytest.fixture(scope="module")
def page() -> np.ndarray:
    img, _ = fx.with_anchors(fx.text_page(seed=3).image)
    return img


@pytest.fixture(scope="module")
def anchors(page: np.ndarray) -> list[tuple[float, float]]:
    return fx.with_anchors(fx.text_page(seed=3).image)[1]


def back(v, pts, deg_m=None):  # type: ignore[no-untyped-def]
    """variant coords → degraded coords (op inverse) → clean coords (degradation inverse)."""
    inv = TransformChain((v.transform,)).inverse(pts)
    assert inv.points is not None, inv.reason
    out = inv.points
    if deg_m is not None:
        m = np.linalg.inv(deg_m)
        arr = np.hstack([np.array(out), np.ones((len(out), 1))]) @ m.T
        out = [(float(x / w), float(y / w)) for x, y, w in arr]
    return out


# ------------------------------------------------------------------ CV01 orientation


def test_cv01_positive_rotated_page_restores_anchors(page, anchors):  # type: ignore[no-untyped-def]
    rotated = np.ascontiguousarray(np.rot90(page, k=-1))  # content turned 90° clockwise
    op = geo.Orientation()
    assert op.diagnose(rotated).triggered
    v = op.apply(rotated)
    assert v.params["rotation"] == 90 and v.image is not None
    assert fx.match(fx.find_squares(v.image), anchors) <= 2.0
    # back-map: variant anchors → rotated input → each lands on a square in the rotated image
    got = TransformChain((v.transform,)).inverse(fx.find_squares(v.image)).points
    assert got is not None and fx.match(fx.find_squares(rotated), got) <= 2.0


def test_cv01_negative_upright_page_not_rotated(page):  # type: ignore[no-untyped-def]
    op = geo.Orientation()
    assert not op.diagnose(page).triggered
    assert op.candidates(page) == [0]


def test_cv01_combined_upside_down_with_noise(page):  # type: ignore[no-untyped-def]
    deg = fx.gauss_noise(np.ascontiguousarray(np.rot90(page, 2)), 12)
    assert 180 in geo.Orientation().candidates(deg)


@pytest.mark.parametrize("seed", [0, 1, 2])
def test_cv01_solid_bar_does_not_flip_an_upright_page(seed: int) -> None:
    """P2-F10 ablation finding: the dataset's occlusion bar outvoted the text lines and the upright page
    was read as 180°, raising Tesseract CER by ~0.9. A bar may make the page ambiguous, never inverted."""
    data, _, _ = _degrade(synth.generate(seed), "occlude", seed)
    occluded = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    op = geo.Orientation()
    assert op.candidates(occluded) != [180]
    assert op.apply(occluded).params.get("rotation") in (None, 0)


def test_cv01_unrecoverable_sparse_page_left_alone():  # type: ignore[no-untyped-def]
    img = np.full((600, 400, 3), 255, np.uint8)
    cv2.putText(img, "7", (200, 300), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 0, 0), 2)
    op = geo.Orientation()
    assert op.candidates(img) == [0] and not op.diagnose(img).triggered


# ------------------------------------------------------------------ CV02 deskew


def test_cv02_positive_estimates_and_backmaps(page, anchors):  # type: ignore[no-untyped-def]
    deg, m = fx.rotate_bound(page, 4.0)
    op = geo.Deskew()
    d = op.diagnose(deg)
    assert d.triggered and abs(abs(d.metrics["angle"]) - 4.0) <= 0.3
    v = op.apply(deg)
    assert v.image is not None and v.valid_mask is not None
    found = fx.find_squares(v.image)
    assert len(found) == 4
    assert fx.match(back(v, found, m), anchors) <= 3.0
    assert v.image.shape[0] >= deg.shape[0]  # expands, never crops


def test_cv02_negative_straight_page_untouched(page):  # type: ignore[no-untyped-def]
    v = geo.Deskew().apply(page)
    assert v.skipped and v.skipped.startswith("no_reliable_skew")


def test_cv02_combined_skew_plus_noise(page):  # type: ignore[no-untyped-def]
    deg, _ = fx.rotate_bound(page, -6.0)
    d = geo.Deskew().diagnose(fx.gauss_noise(deg, 15))
    assert d.triggered and abs(abs(d.metrics["angle"]) - 6.0) <= 0.4


def test_cv02_unrecoverable_insufficient_text():  # type: ignore[no-untyped-def]
    img = np.full((500, 500, 3), 255, np.uint8)
    cv2.putText(img, "a", (100, 100), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 0), 1)
    v = geo.Deskew().apply(img)
    assert v.image is None and "insufficient_text" in (v.skipped or "")


# ------------------------------------------------------------------ CV03 perspective


def test_cv03_positive_rectifies_and_backmaps(page, anchors):  # type: ignore[no-untyped-def]
    deg, m = fx.perspective(page)
    v = geo.Perspective().apply(deg)
    assert v.image is not None and v.transform is not None and v.transform.op == "homography"
    found = fx.find_squares(v.image)
    assert len(found) == 4
    assert fx.match(back(v, found, m), anchors) <= 4.0


def test_cv03_negative_flat_scan_keeps_original(page):  # type: ignore[no-untyped-def]
    v = geo.Perspective().apply(page)
    assert v.image is None and v.skipped is not None


def test_cv03_combined_perspective_with_shadow(page):  # type: ignore[no-untyped-def]
    deg, _ = fx.perspective(page)
    assert geo.Perspective().diagnose(fx.shadow(deg, 0.35)).triggered


def test_cv03_unrecoverable_cut_corner_keeps_original(page):  # type: ignore[no-untyped-def]
    deg, _ = fx.perspective(page)
    v = geo.Perspective().apply(np.ascontiguousarray(deg[260:, 260:]))
    assert v.image is None and v.skipped is not None


# ------------------------------------------------------------------ CV04 dewarp


def test_cv04_positive_mesh_backmaps_to_clean(page, anchors):  # type: ignore[no-untyped-def]
    deg, mx, my = fx.curl(page, 18.0)
    op = geo.Dewarp()
    assert op.diagnose(deg).triggered
    v = op.apply(deg)
    assert v.image is not None and v.nonlinear_map is not None and v.transform is None
    found = fx.find_squares(v.image)
    assert len(found) == 4
    pts = geo.mesh_inverse(v, found)
    assert pts is not None
    clean = [(x, y + 18.0 * float(np.sin(np.pi * x / page.shape[1]))) for x, y in pts]
    assert fx.match(clean, anchors) <= 3.0
    # TransformChain refuses a planar inverse for a nonlinear chain
    assert (
        TransformChain((), nonlinear=True).inverse([(1.0, 1.0)]).reason
        == "nonlinear_chain_requires_mesh_inverse"
    )


def test_cv04_negative_flat_page(page):  # type: ignore[no-untyped-def]
    assert not geo.Dewarp().diagnose(page).triggered


def test_cv04_combined_curl_plus_noise(page):  # type: ignore[no-untyped-def]
    deg, _, _ = fx.curl(page, 20.0)
    assert geo.Dewarp().diagnose(fx.gauss_noise(deg, 10)).triggered


def test_cv04_unrecoverable_too_few_lines():  # type: ignore[no-untyped-def]
    p = fx.text_page(lines=2)
    deg, _, _ = fx.curl(p.image, 18.0)
    v = geo.Dewarp().apply(deg)
    assert v.image is None and "insufficient_lines" in (v.skipped or "")


# ------------------------------------------------------------------ CV21 border crop


def test_cv21_positive_crops_border_and_backmaps(page, anchors):  # type: ignore[no-untyped-def]
    deg = fx.borders(page, 40)
    v = geo.BorderCrop().apply(deg)
    assert v.image is not None
    found = fx.find_squares(v.image)
    m = np.array([[1, 0, 40], [0, 1, 40], [0, 0, 1]], float)
    assert fx.match(back(v, found, m), anchors) <= 1.0
    assert v.image.shape[0] < deg.shape[0] and v.image.shape[0] > page.shape[0] - 10


def test_cv21_negative_clean_page(page):  # type: ignore[no-untyped-def]
    assert geo.BorderCrop().apply(page).skipped == "no_trusted_border"


def test_cv21_combined_border_noise(page):  # type: ignore[no-untyped-def]
    assert geo.BorderCrop().diagnose(fx.gauss_noise(fx.borders(page, 30), 10)).triggered


def test_cv21_unrecoverable_mostly_dark_frame():  # type: ignore[no-untyped-def]
    img = np.full((400, 400, 3), 10, np.uint8)
    img[190:210, 190:210] = 255
    assert not geo.BorderCrop().diagnose(img).triggered


# ------------------------------------------------------------------ CV22 small text upscale


def test_cv22_positive_upscales_small_text(page):  # type: ignore[no-untyped-def]
    small = fx.tiny_text(page, 0.35)
    v = geo.SmallTextUpscale().apply(small)
    assert v.image is not None and v.warning == "interpolated_pixels_no_new_detail"
    f = v.params["factor"]
    assert 1.5 <= f <= 2.0
    pts = TransformChain((v.transform,)).inverse([(10.0 * f, 20.0 * f)]).points
    assert pts is not None and abs(pts[0][0] - 10) < 1e-6


def test_cv22_negative_normal_text(page):  # type: ignore[no-untyped-def]
    assert geo.SmallTextUpscale().apply(page).skipped == "text_not_small"


def test_cv22_combined_small_and_jpeg(page):  # type: ignore[no-untyped-def]
    assert geo.SmallTextUpscale().diagnose(fx.jpeg(fx.tiny_text(page, 0.4), 30)).triggered


def test_cv22_unrecoverable_pixel_budget():  # type: ignore[no-untyped-def]
    big = np.full((3200, 4200, 3), 255, np.uint8)
    for y in range(40, 3200, 40):
        cv2.putText(big, "net 12.50 tax", (40, y), cv2.FONT_HERSHEY_SIMPLEX, 0.3, (0, 0, 0), 1)
    assert geo.SmallTextUpscale().apply(big).skipped == "pixel_budget_exceeded"


# ------------------------------------------------------------------ CV23 tiling


def test_cv23_positive_long_canvas_tiles_cover_and_overlap():  # type: ignore[no-untyped-def]
    long = np.full((9000, 300, 3), 255, np.uint8)
    long[::50] = 0
    v = geo.Tiling().apply(long, {"tile": 1000, "overlap": 0.15})
    tiles = v.annotations["tiles"]
    covered = np.zeros(9000, bool)
    for _, y0, _, y1 in tiles:
        covered[y0:y1] = True
    assert covered.all()
    ys = sorted({t[1] for t in tiles})
    assert all(0 < b - a <= 1000 for a, b in zip(ys, ys[1:], strict=False))
    assert len(v.layers) == len(tiles)


def test_cv23_negative_normal_page(page):  # type: ignore[no-untyped-def]
    assert not geo.Tiling().diagnose(page).triggered


def test_cv23_unrecoverable_bad_overlap(page):  # type: ignore[no-untyped-def]
    assert geo.Tiling().apply(page, {"overlap": 0.5}).skipped == "overlap_out_of_range"


# ------------------------------------------------------------------ CV26 spread split


def test_cv26_positive_spine_split(page):  # type: ignore[no-untyped-def]
    a, b = fx.text_page(400, 600, seed=1).image, fx.text_page(400, 600, seed=2).image
    v = geo.SpreadSplit().apply(fx.two_pages(a, b))
    assert set(v.layers) == {"left", "right"} and v.annotations["physical_page"] == "same"


def test_cv26_negative_two_column_page_not_split():  # type: ignore[no-untyped-def]
    a, b = fx.text_page(400, 600, seed=1).image, fx.text_page(400, 600, seed=2).image
    gap = np.full((600, 30, 3), 255, np.uint8)
    assert not geo.SpreadSplit().diagnose(np.hstack([a, gap, b])).triggered


def test_cv26_combined_spread_with_noise():  # type: ignore[no-untyped-def]
    a, b = fx.text_page(400, 600, seed=1).image, fx.text_page(400, 600, seed=2).image
    assert geo.SpreadSplit().diagnose(fx.gauss_noise(fx.two_pages(a, b), 8)).triggered


def test_cv26_unrecoverable_text_across_gutter():  # type: ignore[no-untyped-def]
    a, b = fx.text_page(400, 600, seed=1).image, fx.text_page(400, 600, seed=2).image
    sp = fx.two_pages(a, b)
    cv2.putText(
        sp, "contract total across the gutter", (250, 300), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0, 0, 0), 2
    )
    assert not geo.SpreadSplit().diagnose(sp).triggered


# ------------------------------------------------------------------ CV27 local orientation


def _mixed() -> np.ndarray:
    base = fx.text_page(900, 900, lines=8, seed=5).image
    block = fx.text_page(420, 260, lines=5, seed=6, scale=0.8).image
    base[560:900, 470:730] = np.rot90(block[:340] if block.shape[0] >= 340 else block, 1)[:340, :260]
    return base


def test_cv27_positive_vertical_block_detected():  # type: ignore[no-untyped-def]
    v = geo.LocalOrientation().apply(_mixed())
    assert v.annotations["rois"] and v.annotations["rois"][0]["rotation"] == 270


def test_cv27_negative_uniform_page(page):  # type: ignore[no-untyped-def]
    assert not geo.LocalOrientation().diagnose(page).triggered


def test_cv27_combined_with_noise():  # type: ignore[no-untyped-def]
    assert geo.LocalOrientation().diagnose(fx.gauss_noise(_mixed(), 8)).triggered


def test_cv27_unrecoverable_all_vertical_left_to_cv01(page):  # type: ignore[no-untyped-def]
    v = geo.LocalOrientation().apply(np.ascontiguousarray(np.rot90(page, 1)))
    assert v.skipped == "no_local_direction_conflict"


# ------------------------------------------------------------------ CV35 mirror


def test_cv35_positive_exif_mirror_unapplied_backmaps(page, anchors):  # type: ignore[no-untyped-def]
    deg = fx.mirror(page)
    v = geo.MirrorCandidate().apply(deg, {"exif_orientation": 2, "exif_applied": False})
    assert v.image is not None
    assert fx.match(fx.find_squares(v.image), anchors) <= 1.5
    w = page.shape[1]
    got = TransformChain((v.transform,)).inverse(anchors).points
    assert got is not None and fx.match([(w - x, y) for x, y in got], anchors) <= 1e-6


def test_cv35_negative_exif_applied_once_no_mirror(page):  # type: ignore[no-untyped-def]
    op = geo.MirrorCandidate()
    assert not op.diagnose(page).triggered
    assert op.apply(page, {"exif_orientation": 2, "exif_applied": True}).skipped == "exif_applied_once"


def test_cv35_combined_independent_sampling_signal(page):  # type: ignore[no-untyped-def]
    v = geo.MirrorCandidate().apply(fx.gauss_noise(fx.mirror(page), 8), {"mirror_signal": True})
    assert v.annotations["reason"] == "independent_sampling"


def test_cv35_unrecoverable_no_signal(page):  # type: ignore[no-untyped-def]
    assert geo.MirrorCandidate().apply(fx.mirror(page)).skipped == "no_signal"


# ------------------------------------------------------------------ CV38 multi-sheet


def _desk(n: int) -> np.ndarray:
    desk = np.full((900, 1300, 3), 60, np.uint8)
    for i in range(n):
        sheet = fx.text_page(380, 520, lines=6, seed=10 + i).image
        x = 80 + i * 600
        desk[150:670, x : x + 380] = sheet
    return desk


def test_cv38_positive_two_sheets_separate_rois():  # type: ignore[no-untyped-def]
    v = geo.MultiSheet().apply(_desk(2))
    assert len(v.layers) == 2 and len(v.annotations["sheets"]) == 2


def test_cv38_negative_single_sheet():  # type: ignore[no-untyped-def]
    assert not geo.MultiSheet().diagnose(_desk(1)).triggered


def test_cv38_negative_two_column_page(page):  # type: ignore[no-untyped-def]
    assert not geo.MultiSheet().diagnose(page).triggered


def test_cv38_combined_with_noise():  # type: ignore[no-untyped-def]
    assert geo.MultiSheet().diagnose(fx.gauss_noise(_desk(2), 8)).triggered


def test_cv38_unrecoverable_overlapping_sheets_not_split():  # type: ignore[no-untyped-def]
    desk = np.full((900, 1300, 3), 60, np.uint8)
    desk[150:670, 80:460] = 255
    desk[300:820, 400:780] = 255
    assert not geo.MultiSheet().diagnose(desk).triggered


# ------------------------------------------------------------------ CV39 anisotropy


def test_cv39_positive_stretched_scan_restored(page):  # type: ignore[no-untyped-def]
    deg = fx.anisotropic(page, 1.6)
    op = geo.Anisotropy()
    d = op.diagnose(deg)
    assert d.triggered and 1.35 <= d.metrics["ratio"] <= 1.9
    v = op.apply(deg)
    assert v.image is not None and abs(v.image.shape[1] - page.shape[1]) / page.shape[1] < 0.15


def test_cv39_negative_isotropic(page):  # type: ignore[no-untyped-def]
    assert not geo.Anisotropy().diagnose(page).triggered


def test_cv39_combined_stretch_noise(page):  # type: ignore[no-untyped-def]
    assert geo.Anisotropy().diagnose(fx.gauss_noise(fx.anisotropic(page, 1.7), 8)).triggered


def test_cv39_unrecoverable_no_strokes():  # type: ignore[no-untyped-def]
    img = np.full((300, 300, 3), 255, np.uint8)
    img[100:110, 100:110] = 0
    assert geo.Anisotropy().apply(img).skipped == "no_measured_anisotropy"
