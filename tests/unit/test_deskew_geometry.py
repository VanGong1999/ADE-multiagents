"""Photometric controls and geometry checks for the deskewed render and high-resolution reads."""

import cv2
import numpy as np
import pytest
from pydantic import ValidationError

from omniocr.cv.deskew import correct, grid_view
from omniocr.data_factory.receipt import purchase_receipt
from omniocr.domain.deskew import DeskewProbe
from omniocr.intake.sandbox import SandboxError, run_worker

pytestmark = pytest.mark.unit


def page(angle=0.0):
    img = np.full((800, 650, 3), 255, dtype=np.uint8)
    for y in range(100, 720, 70):
        cv2.putText(
            img, "No. 7126  Qty 3  Price 125.50", (70, y), cv2.FONT_HERSHEY_SIMPLEX, 0.85, (0, 0, 0), 2
        )
    return cv2.warpAffine(
        img, cv2.getRotationMatrix2D((325, 400), angle, 1.0), (650, 800), borderValue=(255, 255, 255)
    )


@pytest.mark.parametrize("angle", [0, 0.2, 15.0])
def test_controls_do_not_change_pixels(angle):
    src = page(angle)
    before = src.copy()
    out, probe = correct(src, 1_000_000)
    assert probe.angle_ccw == 0 and np.array_equal(out, before)
    assert grid_view(src) is None


def test_sparse_and_limit():
    img = np.full((500, 600, 3), 255, dtype=np.uint8)
    cv2.line(img, (5, 266), (595, 200), (0, 0, 0), 3)
    assert correct(img, 500_000)[1].reason == "sparse"
    assert correct(page(5), 650 * 800)[1].reason == "limit"


@pytest.mark.parametrize("angle", [2.7, -5.0])
def test_valid_domain_and_rotation_roundtrip(angle):
    src = page(angle)
    out, probe = correct(src, 1_000_000)
    assert probe.angle_ccw == pytest.approx(-angle, abs=0.3)
    assert probe.size() == out.shape[1::-1]
    points = np.array([[0, 0, 1], [650, 0, 1], [0, 800, 1], [650, 800, 1], [340, 60, 1]]).T
    dst = np.asarray(probe.source_to_render) @ points
    assert (
        np.all(dst >= -1e-8)
        and (dst[0] <= out.shape[1] + 1e-8).all()
        and (dst[1] <= out.shape[0] + 1e-8).all()
    )
    assert np.allclose(np.asarray(probe.render_to_source) @ dst, points)
    payload = probe.model_dump(mode="json")
    assert DeskewProbe.model_validate(payload, strict=True) == probe
    for edit in (
        {"gain": 1.0},
        {"residual": 2.0},
        {"angle_ccw": -probe.angle_ccw},
        {"reason": "weak"},
        {"render_to_source": np.eye(3).tolist()},
    ):
        with pytest.raises(ValidationError):
            DeskewProbe.model_validate(payload | edit)


def test_grid_variant_requires_both_axes_and_keeps_digits():
    layer = np.full((720, 900, 3), 255, dtype=np.uint8)
    for y in range(100, 601, 100):
        cv2.line(layer, (100, y), (800, y), (0, 0, 0), 2)
    assert grid_view(layer) is None
    for x in range(100, 801, 175):
        cv2.line(layer, (x, 100), (x, 600), (0, 0, 0), 2)
    cv2.putText(layer, "-7.23", (137, 170), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0, 0, 0), 3)
    src = layer.copy()
    result = grid_view(layer)
    assert result is not None
    out, grids = result
    assert grids == 1 and not np.array_equal(out, src) and np.array_equal(layer, src)
    assert np.array_equal(out[110:190, 112:256], src[110:190, 112:256])


@pytest.mark.parametrize("turn,mode", [(0, "roi"), (90, "roi"), (270, "roi_pixel_turn")])
def test_high_resolution_skew_maps_same_source(tmp_path, turn, mode):
    from tools.evaluate_deskew import sample

    source = tmp_path / "s.pdf"
    source.write_bytes(sample(purchase_receipt(500, english=True).pdf, "pdf", -4.5))
    render = tmp_path / "base.png"
    meta = run_worker(
        ["render", str(source), "application/pdf", "0", "200", "25000000", str(render), str(turn), "deskew"]
    )
    base = cv2.imread(str(render), cv2.IMREAD_GRAYSCALE)
    angle = meta["deskew"]["angle_ccw"]
    assert angle
    # Locate a high ink region without supplying ground truth to the recognizer.
    counts = cv2.boxFilter((base < 100).astype(np.float32), -1, (400, 220))
    counts[:120, :] = counts[-120:, :] = 0
    counts[:, :210] = counts[:, -210:] = 0
    y, x = np.unravel_index(counts.argmax(), counts.shape)
    target = base[y - 110 : y + 110, x - 200 : x + 200]
    path = tmp_path / "crop.png"
    args = [
        mode,
        str(source),
        "0",
        "200",
        "400",
        str(x - 200),
        str(y - 110),
        str(x + 200),
        str(y + 110),
        "4500000",
        str(path),
        str(turn),
        str(angle),
    ]
    info = run_worker(args)
    assert info["roi_to_base"] == [[0.5, 0, x - 200], [0, 0.5, y - 110], [0, 0, 1]]
    cropped = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
    assert cropped.shape == (440, 800)
    small = cv2.resize(cropped, (400, 220), interpolation=cv2.INTER_AREA)
    assert np.corrcoef(small.ravel(), target.ravel())[0, 1] > 0.85
    args[9] = "5000"
    with pytest.raises(SandboxError):
        run_worker(args)
