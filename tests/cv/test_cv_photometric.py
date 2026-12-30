"""Photometric/colour operators: positive (measured gain vs clean ink), negative, combined, unrecoverable."""

from __future__ import annotations

import cv2
import numpy as np
import pytest

from omniocr.cv import fixtures as fx
from omniocr.cv import photometric as ph
from omniocr.cv.base import ink_mask, luma


@pytest.fixture(scope="module")
def clean() -> np.ndarray:
    return fx.text_page(seed=7).image


def iou(img: np.ndarray, ref: np.ndarray) -> float:
    a, b = ink_mask(luma(img)), ink_mask(luma(ref))
    return float((a & b).sum() / max(1, (a | b).sum()))


def improved(op, deg, clean, margin=0.02):  # type: ignore[no-untyped-def]
    v = op.apply(deg)
    assert v.image is not None, v.skipped
    assert iou(v.image, clean) >= iou(deg, clean) + margin, (iou(v.image, clean), iou(deg, clean))
    return v


def flat() -> np.ndarray:
    return np.full((200, 200, 3), 128, np.uint8)


# ------------------------------------------------------------------ CV05 background


def test_cv05_positive_shadow(clean):  # type: ignore[no-untyped-def]
    improved(ph.BackgroundNormalize(), fx.shadow(clean, 0.7), clean)


def test_cv05_negative_even(clean):  # type: ignore[no-untyped-def]
    assert ph.BackgroundNormalize().apply(clean).skipped == "background_even"


def test_cv05_combined_shadow_noise(clean):  # type: ignore[no-untyped-def]
    assert ph.BackgroundNormalize().diagnose(fx.gauss_noise(fx.shadow(clean, 0.6), 8)).triggered


def test_cv05_unrecoverable_black_region_marked_invalid(clean):  # type: ignore[no-untyped-def]
    v = ph.BackgroundNormalize().apply(fx.shadow(clean, 0.95))
    assert v.valid_mask is not None and not v.valid_mask.all() and v.warning == "gain_capped_dark_region"


# ------------------------------------------------------------------ CV06 CLAHE


def test_cv06_positive_low_contrast(clean):  # type: ignore[no-untyped-def]
    deg = fx.low_contrast(clean)
    v = ph.Clahe().apply(deg)
    assert v.image is not None and v.quality_after["contrast"] > v.quality_before["contrast"] * 1.5


def test_cv06_negative(clean):  # type: ignore[no-untyped-def]
    assert not ph.Clahe().diagnose(clean).triggered


def test_cv06_combined_low_contrast_blur(clean):  # type: ignore[no-untyped-def]
    assert ph.Clahe().diagnose(fx.blur(fx.low_contrast(clean), 1.0)).triggered


def test_cv06_unrecoverable_flat():  # type: ignore[no-untyped-def]
    assert ph.Clahe().apply(flat()).skipped == "flat_roi"


# ------------------------------------------------------------------ CV07 gamma


def test_cv07_positive_dark(clean):  # type: ignore[no-untyped-def]
    v = ph.Gamma().apply(fx.dark(clean))
    assert v.image is not None and float(np.percentile(v.image, 90)) > 200


def test_cv07_negative(clean):  # type: ignore[no-untyped-def]
    assert ph.Gamma().apply(clean).skipped == "exposure_ok"


def test_cv07_combined_dark_noise(clean):  # type: ignore[no-untyped-def]
    assert ph.Gamma().diagnose(fx.gauss_noise(fx.dark(clean), 6)).triggered


def test_cv07_unrecoverable_clipped_shadows_flagged(clean):  # type: ignore[no-untyped-def]
    deg = fx.dark(clean, 3.5)
    deg[:300] = 0
    v = ph.Gamma().apply(deg)
    assert (
        v.warning == "clipped_shadows_not_recovered"
        and v.valid_mask is not None
        and not v.valid_mask[:300].any()
    )


# ------------------------------------------------------------------ CV08 glare


def grey_paper(img: np.ndarray) -> np.ndarray:
    return np.minimum(img, 225).astype(np.uint8)


def test_cv08_positive_glare_marked_unreadable(clean):  # type: ignore[no-untyped-def]
    v = ph.Glare().apply(fx.glare(grey_paper(clean)))
    assert v.annotations["unreadable_regions"] and v.annotations["fill"] == "none"


def test_cv08_negative(clean):  # type: ignore[no-untyped-def]
    assert not ph.Glare().diagnose(grey_paper(clean)).triggered


def test_cv08_combined_glare_noise(clean):  # type: ignore[no-untyped-def]
    assert ph.Glare().diagnose(fx.glare(fx.gauss_noise(grey_paper(clean), 4))).triggered


def test_cv08_unrecoverable_white_paper_undetectable(clean):  # type: ignore[no-untyped-def]
    assert ph.Glare().apply(fx.glare(clean)).skipped == "paper_already_white_glare_undetectable"


# ------------------------------------------------------------------ CV09 impulse


def test_cv09_positive_salt_pepper(clean):  # type: ignore[no-untyped-def]
    improved(ph.ImpulseDenoise(), fx.salt_pepper(clean, 0.04), clean, 0.05)


def test_cv09_negative_keeps_decimal_points(clean):  # type: ignore[no-untyped-def]
    assert ph.ImpulseDenoise().apply(clean).skipped == "clean"
    dots = clean.copy()
    for x in range(50, 700, 40):
        cv2.circle(dots, (x, 980), 2, (0, 0, 0), -1)
    assert not ph.ImpulseDenoise().diagnose(dots).triggered


def test_cv09_combined_sp_shadow(clean):  # type: ignore[no-untyped-def]
    assert ph.ImpulseDenoise().diagnose(fx.shadow(fx.salt_pepper(clean, 0.03), 0.4)).triggered


def test_cv09_unrecoverable_bad_kernel(clean):  # type: ignore[no-untyped-def]
    assert ph.ImpulseDenoise().apply(fx.salt_pepper(clean), {"k": 7}).skipped == "kernel_not_3_or_5"


# ------------------------------------------------------------------ CV10 NLM


def test_cv10_positive_gaussian_noise(clean):  # type: ignore[no-untyped-def]
    v = ph.NlmDenoise().apply(fx.gauss_noise(clean, 25))
    assert v.image is not None and v.quality_after["sigma"] < v.quality_before["sigma"] / 2


def test_cv10_negative(clean):  # type: ignore[no-untyped-def]
    assert ph.NlmDenoise().apply(clean).skipped == "clean"


def test_cv10_combined_noise_low_contrast(clean):  # type: ignore[no-untyped-def]
    assert ph.NlmDenoise().diagnose(fx.gauss_noise(fx.low_contrast(clean, 60, 230), 25)).triggered


def test_cv10_unrecoverable_cost_budget():  # type: ignore[no-untyped-def]
    op = ph.NlmDenoise()
    op.MAX_PIXELS = 10_000
    assert (
        op.apply(fx.gauss_noise(fx.text_page(300, 300, lines=4).image, 25)).skipped == "cost_budget_exceeded"
    )


# ------------------------------------------------------------------ CV11 deblock / moiré


def test_cv11_positive_jpeg_blocks(clean):  # type: ignore[no-untyped-def]
    deg = fx.jpeg(fx.low_contrast(clean, 100, 220), 5)
    v = ph.Deblock().apply(deg)
    assert v.image is not None and v.params["mode"] == "blocking"
    assert ph.blockiness(v.image) < ph.blockiness(luma(deg))


def test_cv11_positive_moire(clean):  # type: ignore[no-untyped-def]
    assert ph.Deblock().diagnose(fx.moire(clean, 2.5)).reason == "moire"


def test_cv11_negative_table_lines_not_treated_as_moire():  # type: ignore[no-untyped-def]
    assert not ph.Deblock().diagnose(fx.grid_table()).triggered


def test_cv11_combined_jpeg_noise(clean):  # type: ignore[no-untyped-def]
    assert ph.Deblock().diagnose(fx.jpeg(fx.shadow(fx.low_contrast(clean, 100, 220), 0.3), 5)).triggered


def test_cv11_unrecoverable_flat():  # type: ignore[no-untyped-def]
    assert ph.Deblock().apply(flat()).skipped == "flat_roi"


# ------------------------------------------------------------------ CV12 unsharp


def test_cv12_positive_mild_blur(clean):  # type: ignore[no-untyped-def]
    v = ph.Unsharp().apply(fx.blur(clean, 1.2))
    assert v.image is not None and v.quality_after["sharpness"] > v.quality_before["sharpness"]


def test_cv12_negative_sharp(clean):  # type: ignore[no-untyped-def]
    assert ph.Unsharp().apply(clean).skipped == "sharp"


def test_cv12_combined_blur_jpeg(clean):  # type: ignore[no-untyped-def]
    assert ph.Unsharp().diagnose(fx.jpeg(fx.blur(clean, 1.2), 60)).triggered


def test_cv12_unrecoverable_severe_blur_flagged(clean):  # type: ignore[no-untyped-def]
    assert ph.Unsharp().apply(fx.blur(clean, 6.0)).skipped == "severe_blur"


# ------------------------------------------------------------------ CV14 binarize


@pytest.mark.parametrize("method", ["otsu", "adaptive", "sauvola"])
def test_cv14_positive_binary_views(clean, method):  # type: ignore[no-untyped-def]
    deg = fx.shadow(clean, 0.5)
    v = ph.Binarize().apply(deg, {"method": method})
    assert v.image is not None and set(np.unique(v.image)) <= {0, 255} and v.view == "binary"
    if method != "otsu":
        assert iou(v.image, clean) > 0.6


def test_cv14_negative_colour_page_keeps_colour(clean):  # type: ignore[no-untyped-def]
    colour = clean.copy()
    colour[:, :, 0] = 40
    assert ph.Binarize().diagnose(colour).reason == "colour_kept"


def test_cv14_combined_shadow_noise(clean):  # type: ignore[no-untyped-def]
    v = ph.Binarize().apply(fx.gauss_noise(fx.shadow(clean, 0.5), 8), {"method": "sauvola"})
    assert v.image is not None and v.params["block"] % 2 == 1


def test_cv14_unrecoverable_tiny_roi():  # type: ignore[no-untyped-def]
    roi = np.full((24, 24, 3), 255, np.uint8)
    roi[8:16, 4:20] = 0
    assert ph.Binarize().apply(roi).skipped in {"roi_smaller_than_block", "no_text_scale"}


# ------------------------------------------------------------------ CV15 polarity


def test_cv15_positive_inverted_header(clean):  # type: ignore[no-untyped-def]
    deg = fx.invert_region(clean, 0.3)
    v = improved(ph.Polarity(), deg, clean, 0.05)
    assert 0.2 < v.annotations["inverted_fraction"] < 0.45


def test_cv15_negative(clean):  # type: ignore[no-untyped-def]
    assert ph.Polarity().apply(clean).skipped == "normal_polarity"


def test_cv15_combined_inverted_noise(clean):  # type: ignore[no-untyped-def]
    assert ph.Polarity().diagnose(fx.gauss_noise(fx.invert_region(clean, 0.3), 8)).triggered


def test_cv15_unrecoverable_flat():  # type: ignore[no-untyped-def]
    assert ph.Polarity().apply(np.zeros((300, 300, 3), np.uint8)).skipped == "flat_roi"


# ------------------------------------------------------------------ CV16 morphology


def test_cv16_positive_thick_strokes(clean):  # type: ignore[no-untyped-def]
    thick = 255 - cv2.dilate(255 - clean, np.ones((5, 5), np.uint8))
    d = ph.Morphology().diagnose(thick)
    assert d.triggered and d.reason == "thick_or_merged"
    v = ph.Morphology().apply(thick, {"op": "erode", "k": 3})
    assert v.image is not None


@pytest.mark.parametrize("op", ["open", "close", "erode", "dilate"])
def test_cv16_each_op_is_separate_candidate(clean, op):  # type: ignore[no-untyped-def]
    v = ph.Morphology().apply(clean, {"op": op, "k": 2})
    assert v.params["op"] == op and v.image is not None


def test_cv16_negative_normal(clean):  # type: ignore[no-untyped-def]
    assert not ph.Morphology().diagnose(clean).triggered


def test_cv16_combined_thick_noise(clean):  # type: ignore[no-untyped-def]
    thick = 255 - cv2.dilate(255 - clean, np.ones((5, 5), np.uint8))
    assert ph.Morphology().diagnose(fx.gauss_noise(thick, 5)).triggered


def test_cv16_unrecoverable_unsupported(clean):  # type: ignore[no-untyped-def]
    assert ph.Morphology().apply(clean, {"op": "tophat"}).skipped == "unsupported_morphology"


# ------------------------------------------------------------------ CV17 red stamp


def test_cv17_positive_red_seal_separated(clean):  # type: ignore[no-untyped-def]
    deg = fx.stamp(clean)
    v = improved(ph.RedStamp(), deg, clean, 0.02)
    assert "seal" in v.layers and v.annotations["overlap_inpainted"] is False
    assert (v.layers["seal_mask"] > 0).sum() > 500


def test_cv17_negative(clean):  # type: ignore[no-untyped-def]
    assert ph.RedStamp().apply(clean).skipped == "no_red"


def test_cv17_negative_red_header_kept_as_layer(clean):  # type: ignore[no-untyped-def]
    red = clean.copy()
    cv2.putText(red, "RED HEADER", (60, 40), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (30, 30, 210), 3)
    v = ph.RedStamp().apply(red)
    assert v.layers["seal_mask"][20:45, 60:260].any()


def test_cv17_combined_seal_shadow(clean):  # type: ignore[no-untyped-def]
    assert ph.RedStamp().diagnose(fx.shadow(fx.stamp(clean), 0.3)).triggered


def test_cv17_unrecoverable_grayscale(clean):  # type: ignore[no-untyped-def]
    assert ph.RedStamp().apply(luma(fx.stamp(clean))).skipped == "grayscale_input"


# ------------------------------------------------------------------ CV18 colour layers


def test_cv18_positive_blue_seal(clean):  # type: ignore[no-untyped-def]
    deg = fx.stamp(clean, (200, 60, 30))
    v = improved(ph.ColorLayers(), deg, clean, 0.02)
    assert v.layers


def test_cv18_negative(clean):  # type: ignore[no-untyped-def]
    assert ph.ColorLayers().apply(clean).skipped == "achromatic"


def test_cv18_combined_blue_and_red(clean):  # type: ignore[no-untyped-def]
    v = ph.ColorLayers().apply(fx.stamp(fx.stamp(clean, (200, 60, 30)), center=(0.3, 0.7)))
    assert len(v.layers) >= 2


def test_cv18_unrecoverable_grayscale(clean):  # type: ignore[no-untyped-def]
    assert ph.ColorLayers().apply(luma(clean)).skipped == "grayscale_input"


# ------------------------------------------------------------------ CV19 watermark


def test_cv19_positive_watermark_layer(clean):  # type: ignore[no-untyped-def]
    deg = fx.watermark(clean)
    v = ph.WatermarkLayer().apply(deg)
    assert v.image is not None and "watermark" in v.layers
    ref = luma(clean).astype(int)
    residue_before = int((np.abs(luma(deg).astype(int) - ref) > 12).sum())
    residue_after = int((np.abs(v.image.astype(int) - ref) > 12).sum())
    assert residue_after < 0.3 * residue_before
    assert iou(v.image, clean) >= iou(deg, clean) - 0.005  # text ink preserved


def test_cv19_negative(clean):  # type: ignore[no-untyped-def]
    assert ph.WatermarkLayer().apply(clean).skipped == "no_watermark"


def test_cv19_combined_watermark_noise(clean):  # type: ignore[no-untyped-def]
    assert ph.WatermarkLayer().diagnose(fx.gauss_noise(fx.watermark(clean), 4)).triggered


def test_cv19_unrecoverable_flat():  # type: ignore[no-untyped-def]
    assert ph.WatermarkLayer().apply(flat()).skipped == "flat_roi"


# ------------------------------------------------------------------ CV20 bleed-through


def test_cv20_positive_bleed(clean):  # type: ignore[no-untyped-def]
    back = fx.text_page(seed=99).image
    improved(ph.BleedThrough(), fx.bleed_through(clean, back), clean, 0.0)
    v = ph.BleedThrough().apply(fx.bleed_through(clean, back))
    assert v.image is not None and float((v.image < 255).mean()) < float(
        (luma(fx.bleed_through(clean, back)) < 250).mean()
    )


def test_cv20_negative_weak_text_kept(clean):  # type: ignore[no-untyped-def]
    weak = clean.copy()
    cv2.putText(weak, "faint but real 12.50", (60, 985), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (120, 120, 120), 2)
    v = ph.BleedThrough().apply(weak)
    if v.image is not None:
        assert (v.image[960:995, 60:400] <= 140).sum() > 100
    assert not ph.BleedThrough().diagnose(clean).triggered


def test_cv20_combined_bleed_and_red_seal_kept(clean):  # type: ignore[no-untyped-def]
    deg = fx.stamp(fx.bleed_through(clean, fx.text_page(seed=99).image))
    v = ph.BleedThrough().apply(deg)
    m = ph.red_mask(deg)
    assert v.image is not None and (v.layers["removed"][m] == 0).all()


def test_cv20_unrecoverable_severe(clean):  # type: ignore[no-untyped-def]
    stained = np.full_like(clean, 200)
    stained[:, :] = np.minimum(stained, clean)
    stained[::2] = np.minimum(stained[::2], 230)
    v = ph.BleedThrough().apply(np.concatenate([stained, np.full((50, 800, 3), 255, np.uint8)]))
    assert v.warning == "severe_occlusion_review" or v.skipped
