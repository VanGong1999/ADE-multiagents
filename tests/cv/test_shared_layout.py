"""The sandbox must derive every geometry output from the same bounded page view."""

import json
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pytest

from omniocr.cv import fixtures as fx
from omniocr.cv.base import binary_ink, ink_mask, luma
from omniocr.cv.structure import FormControls, word_boxes
from omniocr.intake.sandbox_worker import INK_SIDE, _ink_regions
from omniocr.layout.ruled_tables import detect_ruled_tables


@pytest.mark.parametrize("kind", ["checkbox", "table", "large", "blank"])
def test_shared_layout_preserves_independent_outputs(
    kind: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    img: np.ndarray
    if kind == "checkbox":
        img, _ = fx.checkboxes([True, False, None])
    elif kind == "blank":
        img = np.full((40, 60), 255, np.uint8)
    else:
        img = fx.grid_table(rows=5, cols=4)
    if img.ndim == 2:
        img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
    if kind == "large":
        img = cv2.resize(img, (3000, 2500))
    original = img.copy()
    scale = min(1.0, INK_SIDE / max(img.shape[:2]))
    small = cv2.resize(img, (2400, 2000), interpolation=cv2.INTER_AREA) if kind == "large" else img
    gray = luma(small)
    _, old = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
    assert np.array_equal(binary_ink(gray), old > 0)
    assert np.array_equal(ink_mask(gray), old > 0)
    words = word_boxes(gray)
    controls = FormControls().controls_from_mask(old, words)
    tables = [t.scaled(scale).to_json() for t in detect_ruled_tables(gray)]
    if kind == "checkbox":
        assert len(controls) == 3
    if kind in ("table", "large"):
        assert tables

    calls = []
    threshold = cv2.threshold

    def counted(*args: Any) -> Any:
        calls.append(args[0].shape)
        return threshold(*args)

    monkeypatch.setattr(cv2, "threshold", counted)
    meta = _ink_regions(img, str(tmp_path / "page"))
    assert calls == [gray.shape]
    assert np.array_equal(img, original)
    assert meta["ink_count"] == len(words)
    assert json.loads((tmp_path / "page.ink.json").read_text())["boxes"] == [
        [round(v / scale) for v in box] for box in words
    ]
    assert json.loads((tmp_path / "page.tables.json").read_text())["tables"] == json.loads(json.dumps(tables))
    if controls:
        assert json.loads((tmp_path / "page.controls.json").read_text())["controls"] == [
            {
                **c,
                "box": [round(v / scale) for v in c["box"]],
                "label_box": [round(v / scale) for v in c["label_box"]] if c["label_box"] else None,
            }
            for c in controls
        ]
    else:
        assert "controls_path" not in meta


def test_noisy_page_preserves_small_marks_and_limits_contours(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A disconnected mark inside a frame counts towards its fill. Thousands
    # of printer specks outside must not turn into Python contour objects.
    img = np.full((540, 560), 255, np.uint8)
    img[80::4, ::4] = 0
    for x, width in ((5, 14), (60, 24), (120, 60)):
        cv2.rectangle(img, (x, 5), (x + width - 1, 4 + width), 0, 1)
        img[10:14, x + 5 : x + 9] = 0
    words = word_boxes(img)
    controls = FormControls().controls(img, words)
    assert len(controls) == 3 and all(c["fill"] > 0 for c in controls)
    contours = cv2.findContours
    counts = []

    def counted(*args: Any) -> Any:
        result = contours(*args)
        counts.append(len(result[0]))
        return result

    monkeypatch.setattr(cv2, "findContours", counted)
    meta = _ink_regions(cv2.cvtColor(img, cv2.COLOR_GRAY2BGR), str(tmp_path / "page"))
    assert meta["ink_count"] == len(words)
    assert json.loads((tmp_path / "page.controls.json").read_text())["controls"] == controls
    assert counts and max(counts) < 20


def test_fragmented_page_keeps_total_and_order_when_truncated(tmp_path: Path) -> None:
    from omniocr.intake.sandbox_worker import MAX_INK_BOXES

    gray = np.full((640, 480), 255, np.uint8)
    gray[::5, ::8] = 0
    gray[1::5, ::8] = 0
    gray[-5:, -5:] = 0
    words = word_boxes(gray)
    assert len(words) > MAX_INK_BOXES
    meta = _ink_regions(cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR), str(tmp_path / "page"))
    assert meta["ink_truncated"] and meta["median_ink_height"] is None
    assert meta["ink_count"] == len(words)
    assert json.loads((tmp_path / "page.ink.json").read_text())["boxes"] == [
        list(box) for box in words[:MAX_INK_BOXES]
    ]


@pytest.mark.parametrize("density", [0.0, 0.01, 0.08, 0.4, 1.0])
def test_word_geometry_matches_component_reference(density: float) -> None:
    from omniocr.cv.structure import layout_candidates

    mask = (np.random.default_rng(259).random((415, 507)) < density).astype(np.uint8)
    _, _, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    heights = [int(row[3]) for row in stats[1:] if row[4] >= 4]
    width = max(3, int((float(np.median(heights)) if heights else 10) * 0.6))
    joined = cv2.dilate(mask, np.ones((1, width), np.uint8))
    _, _, stats, _ = cv2.connectedComponentsWithStats(joined, connectivity=8)
    expected = [(x, y, x + w, y + h) for x, y, w, h, area in stats[1:].tolist() if area >= 6]
    boxes, source = layout_candidates(mask)
    assert boxes == expected
    detector = FormControls()
    assert detector.controls_from_mask(mask, boxes, contour_mask=source) == detector.controls_from_mask(
        mask, boxes
    )
