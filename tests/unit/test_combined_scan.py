"""Geometry and no-harm checks for the CPU compound scan path."""

import cv2
import numpy as np
import pytest

from omniocr.cv import fixtures as fx
from omniocr.cv.deskew import warp
from omniocr.cv.scan_recovery import _refine, prepare
from omniocr.domain.deskew import DeskewProbe
from omniocr.domain.scan_recovery import COMPOUND, METHOD, RecoveryProbe


@pytest.mark.parametrize("stamp_first", [False, True])
def test_combined_variants_preserve_reference_and_restore_strokes(stamp_first):
    clean = fx.text_page(w=1200, h=1480, lines=22, scale=1.25).image

    def stamp(img):
        return fx.stamp(img, center=(0.34, 0.32))

    raw = fx.motion_blur(stamp(clean), 15) if stamp_first else stamp(fx.motion_blur(clean, 15))
    before = raw.copy()
    shown, report, read = prepare(raw, 12_000_000)
    assert np.array_equal(before, raw) and np.array_equal(shown, raw)
    r = report.recovery
    assert read is not None and r.reason == "horizontal" and r.length == 15 and r.red_pixels > 0
    assert r.method == METHOD and r.ringing < 0.035

    def err(img):
        return np.mean((img.astype(np.float32) - clean) ** 2)

    assert err(read) < err(raw) * 0.50


def test_deblur_allows_measurement_of_skew_with_same_reference_transform():
    clean = fx.text_page(w=1150, h=1470, lines=22, scale=1.2).image
    raw = fx.motion_blur(fx.rotate_bound(clean, 4)[0], 17)
    shown, d, read = prepare(raw, 12_000_000)
    assert read is not None and d.recovery.length == 17
    assert d.angle_ccw == pytest.approx(-4, abs=0.35)
    assert shown.shape == read.shape and np.array_equal(shown, warp(raw, d.angle_ccw))
    assert not np.array_equal(shown, read)
    assert np.allclose(np.array(d.render_to_source) @ np.array(d.source_to_render), np.eye(3))


def test_other_ink_noise_and_overflow_do_not_create_grayscale_variants():
    clean = fx.text_page(w=1100, h=1350, lines=20, scale=1.25).image
    blurred = fx.motion_blur(clean, 15)
    blurred[103, 104] = (255, 10, 20)
    stamped = fx.motion_blur(fx.stamp(clean, center=(0.36, 0.31)), 15)
    cv2.putText(stamped, "NOTE", (35, 1170), cv2.FONT_HERSHEY_SIMPLEX, 1.5, (30, 30, 240), 3)
    for raw in [blurred, stamped, fx.gauss_noise(clean, sigma=6, seed=21), clean[:44]]:
        _, d, r = prepare(raw, 12_000_000)
        assert r is None and not d.recovery.applied
    flat = np.full((320, 400), 255, np.uint8)
    assert _refine(flat, flat, 19) is None


def test_recovery_provenance_cannot_claim_an_unexecuted_transform():
    measurements = dict(length=17, support=0.42, ringing=0.01)
    with pytest.raises(ValueError):
        RecoveryProbe(reason="horizontal", red_pixels=15, **measurements)
    with pytest.raises(ValueError):
        RecoveryProbe(reason="aligned_horizontal", **measurements)
    aligned = RecoveryProbe(method=METHOD, reason="aligned_horizontal", **measurements)
    with pytest.raises(ValueError):
        DeskewProbe(width=500, height=600, reason="straight", recovery=aligned)
    combined = RecoveryProbe(method=METHOD, reason="horizontal", red_pixels=500000, **measurements)
    with pytest.raises(ValueError):
        DeskewProbe(width=500, height=600, reason="straight", recovery=combined)


@pytest.mark.parametrize("vertical", [False, True])
def test_smeared_stamp_contrast_is_local_and_reduces_error(vertical):
    clean = fx.text_page(w=1200, h=1480, lines=22, scale=1.25).image
    stamped = fx.stamp(clean, center=(0.34, 0.32))
    raw = (
        fx.motion_blur(stamped.transpose(1, 0, 2), 15).transpose(1, 0, 2).copy()
        if vertical
        else fx.motion_blur(stamped, 15)
    )
    original = raw.copy()
    _, legacy, base = prepare(raw, 12_000_000, method=COMPOUND)
    shown, d, current = prepare(raw, 12_000_000)
    assert np.array_equal(shown, original) and np.array_equal(raw, original)
    assert legacy.recovery.method == "scan-recovery-v2" and "contrast" not in legacy.recovery.model_dump()
    assert legacy.angle_ccw == d.angle_ccw == 0
    patch = d.recovery.contrast
    mask = cv2.subtract(raw[:, :, 2], raw[:, :, 1]) > 12
    changed = np.any(current != base, axis=2)
    assert patch and patch.changed == changed.sum() and patch.residual < 5
    assert not changed[~mask].any() and not changed[base[:, :, 0] >= 240].any()
    assert cv2.boundingRect(mask.astype(np.uint8)) == (patch.x, patch.y, patch.width, patch.height)

    def error(image):
        return np.mean((clean[mask].astype(np.float32) - image[mask]) ** 2)

    assert error(current) < error(base) * 0.4
    assert DeskewProbe.model_validate_json(d.model_dump_json(), strict=True) == d
    for altered in (
        dict(method="scan-recovery-v2"),
        dict(red_pixels=0),
        dict(contrast=patch.model_dump() | dict(x=d.width)),
        dict(contrast=patch.model_dump() | dict(residual=8.0)),
    ):
        with pytest.raises(ValueError):
            DeskewProbe.model_validate(d.model_dump() | dict(recovery=d.recovery.model_dump() | altered))


def test_no_contrast_stage_without_support():
    from omniocr.cv.scan_recovery import _restore_contrast

    original = fx.text_page(w=1200, h=1480, lines=22, scale=1.25).image
    ink = fx.motion_blur(fx.stamp(original, center=(0.34, 0.32)), 15)
    for gray in [255, 238, 120]:
        flat = np.full_like(original, gray)
        assert _restore_contrast(ink, flat, 15, False) is None
        assert (flat == gray).all()
    for page in [original, fx.stamp(original), fx.stamp(fx.motion_blur(original, 15), center=(0.34, 0.32))]:
        _, prior, a = prepare(page, 12_000_000, method=COMPOUND)
        _, current, b = prepare(page, 12_000_000)
        assert current.recovery.contrast is None and np.array_equal(a, b)
        assert prior.recovery.reason == current.recovery.reason


def test_partial_ink_requires_both_precheck_and_post_inverse_support(monkeypatch):
    from tools.evaluate_line_repairs import cohort

    from omniocr.cv import scan_recovery
    from omniocr.domain.scan_recovery import CONTRAST

    data = next(img for name, img, _ in cohort("confirmation") if name == "1-compound")
    page = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    original = page.copy()
    _, prior, old = prepare(page, 12_000_000, method=CONTRAST)
    assert old is None and prior.recovery.reason == "color"
    assert "partial_ink" not in prior.recovery.model_dump()
    visible, decision, view = prepare(page, 12_000_000)
    probe = decision.recovery
    assert probe.method == METHOD and probe.partial_ink and probe.contrast and probe.reason == "vertical"
    assert probe.length == 15 and probe.contrast.residual <= 5 and view.shape == visible.shape
    assert decision.angle_ccw == pytest.approx(3.5, abs=0.4)
    assert np.array_equal(visible, warp(original, decision.angle_ccw))
    for patch in (dict(contrast=None), dict(method=CONTRAST), dict(red_pixels=0)):
        with pytest.raises(ValueError):
            RecoveryProbe.model_validate(probe.model_dump() | patch)
    monkeypatch.setattr(scan_recovery, "_restore_contrast", lambda *args, **kwargs: None)
    visible, refused, view = prepare(page, 12_000_000)
    assert view is None and refused.recovery.reason == "color" and not refused.recovery.partial_ink
    assert np.array_equal(page, original)
    assert np.array_equal(visible, warp(original, refused.angle_ccw))


@pytest.mark.parametrize("vertical", [False, True])
def test_seal_then_motion_then_rotation_requires_axis_and_ink_evidence(vertical, monkeypatch):
    from tools.evaluate_line_repairs import cohort

    from omniocr.cv import scan_recovery
    from omniocr.domain.scan_recovery import PARTIAL

    _, data, _ = next(cohort("clean"))
    clean = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    seal = fx.stamp(clean, center=(0.28, 0.33))
    blurred = (
        fx.motion_blur(seal.transpose(1, 0, 2), 11).transpose(1, 0, 2).copy()
        if vertical
        else fx.motion_blur(seal, 11)
    )
    raw = fx.rotate_bound(blurred, 4.5)[0]
    before = raw.copy()
    _, prior, old = prepare(raw, 12_000_000, method=PARTIAL)
    assert old is None and prior.recovery.reason == "color"
    visible, report, read = prepare(raw, 12_000_000)
    assert np.array_equal(raw, before) and np.array_equal(visible, warp(raw, report.angle_ccw))
    assert read is not None and read.shape == visible.shape
    assert report.angle_ccw == pytest.approx(-4.5, abs=0.4)
    p = report.recovery
    assert p.method == METHOD and p.reason == ("aligned_vertical" if vertical else "aligned_horizontal")
    assert p.red_pixels > 0 and p.length == 11 and p.contrast and p.contrast.residual <= 5
    expected = warp(fx.rotate_bound(clean, 4.5)[0], report.angle_ccw)
    assert cv2.norm(expected, read, cv2.NORM_L1) < cv2.norm(expected, visible, cv2.NORM_L1)
    with pytest.raises(ValueError):
        RecoveryProbe.model_validate(p.model_dump() | {"method": PARTIAL})
    if vertical:
        assert p.partial_ink
        monkeypatch.setattr(scan_recovery, "_restore_contrast", lambda *args, **kwargs: None)
        assert prepare(raw, 12_000_000)[2] is None
    else:
        raw[100, 100] = (245, 15, 15)
        assert prepare(raw, 12_000_000)[2] is None
