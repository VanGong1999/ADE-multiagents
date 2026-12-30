import cv2
import numpy as np
import pytest

from omniocr.cv import fixtures as fx
from omniocr.cv.scan_recovery import recover


@pytest.mark.parametrize("length", [11, 17, 23, 29, 33])
@pytest.mark.parametrize("vertical", [False, True])
def test_motion_recovery_estimates_kernel_without_using_truth(length, vertical):
    clean = fx.text_page(970, 1260, lines=20, scale=1.2).image
    if vertical:
        degraded = fx.motion_blur(clean.transpose(1, 0, 2).copy(), length).transpose(1, 0, 2).copy()
    else:
        degraded = fx.motion_blur(clean, length)
    before = degraded.copy()
    out, decision = recover(degraded)
    assert decision.reason == ("vertical" if vertical else "horizontal"), decision
    assert decision.length == length and decision.ringing < 0.035
    assert out is not None and out.shape == clean.shape

    def err(a):
        return np.mean((a.astype(float) - clean) ** 2)

    assert err(out) < 0.35 * err(degraded)
    assert np.array_equal(before, degraded)


def test_recovery_rejects_noisy_and_unreliable_motion():
    clean = fx.text_page().image
    for negative in [
        clean,
        fx.blur(clean),
        fx.gauss_noise(fx.motion_blur(clean, 19), sigma=5, seed=7),
        fx.shadow(clean),
        fx.low_contrast(clean),
        np.full_like(clean, 210),
        fx.grid_table(),
    ]:
        out, report = recover(negative)
        assert out is None and not report.applied
    assert recover(clean[:50])[0] is None


def test_red_ink_preserves_headers_and_opaque_red():
    clean = fx.text_page(w=1100, h=1350, lines=20, scale=1.25).image
    cv2.putText(clean, "RED TITLE", (24, 1020), cv2.FONT_HERSHEY_SIMPLEX, 1.7, (42, 42, 228), 4)
    assert recover(clean)[0] is None
    opaque = clean.copy()
    cv2.circle(opaque, (450, 360), 135, (10, 10, 200), 7)
    assert recover(opaque)[0] is None
    stamped = fx.stamp(clean, center=(0.36, 0.31))
    out, report = recover(stamped)
    assert out is not None and report.reason == "red_stamp"
    assert np.array_equal(out[900:], clean[900:])
    assert np.count_nonzero(abs(out.astype(float) - clean) > 12) < 0.1 * np.count_nonzero(stamped != clean)


def test_unstable_edges_abstain_and_emit_only_measurements():
    sample = fx.text_page(600, 650, lines=20, scale=1.08).image
    view, report = recover(fx.motion_blur(sample, 31))
    assert view is None and report.reason == "ringing" and report.length == 31
    assert report.ringing >= 0.035


def test_multi_seal_and_red_noise_do_not_trigger(monkeypatch):
    clean = fx.text_page(w=1210, h=1200, lines=22, scale=1.12).image
    seals = fx.stamp(fx.stamp(clean, center=(0.24, 0.27)), center=(0.68, 0.45))
    assert recover(seals)[0] is None
    clean[::2, ::2] = (20, 20, 230)

    def blocked(*args, **kwargs):
        pytest.fail("a noisy input must not be expanded to individual contours")

    monkeypatch.setattr(cv2, "findContours", blocked)
    assert recover(clean)[0] is None


def test_handoff_rejects_invented_variant_provenance():
    from omniocr.domain.deskew import DeskewReport
    from omniocr.domain.scan_recovery import RecoveryProbe

    with pytest.raises(ValueError):
        RecoveryProbe(reason="horizontal", support=0.5, length=15, ringing=0.06)
    with pytest.raises(ValueError):
        RecoveryProbe(reason="red_stamp", red_pixels=0)
    base = dict(width=600, height=500, reason="straight", original_sha256="a" * 64)
    red = RecoveryProbe(reason="red_stamp", red_pixels=430)
    for bad in (
        dict(recovery=red),
        dict(recovery_artifact_id="id", ocr_sha256="b" * 64),
        dict(recovery=red, recovery_artifact_id="id", ocr_sha256="a" * 64),
        dict(recovery=red, recovery_artifact_id="id", ocr_sha256="b" * 64, reason="alpha"),
    ):
        with pytest.raises(ValueError):
            DeskewReport.model_validate(base | bad)
