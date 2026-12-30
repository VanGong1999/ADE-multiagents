"""Diagnostic-only CV01 support, no OCR or document-specific labels."""

import cv2
import numpy as np
import pytest
from pydantic import ValidationError

from omniocr.cv.number_orientation import diagnose
from omniocr.domain.orientation import OrientationReport


def numbers(lines: int = 5) -> np.ndarray:
    img = np.full((420, 750), 255, np.uint8)
    for i in range(lines):
        cv2.putText(img, "402357365.42", (20, 60 + i * 70), cv2.FONT_HERSHEY_DUPLEX, 1.55, 0, 4)
    return img


@pytest.mark.parametrize("k", range(4))
def test_numeric_direction_has_four_distinct_corrections(k: int) -> None:
    gray = np.rot90(numbers(), k)
    copy = gray.copy()
    report = diagnose(gray)
    assert report.reason == "consensus" and report.clockwise == k * 90
    assert report.votes[k] >= 7 and report.bands >= 3 and np.array_equal(copy, gray)
    with pytest.raises(ValidationError):
        OrientationReport.model_validate({**report.model_dump(), "clockwise": (k + 1) % 4 * 90})


def test_underdetermined_or_conflicting_layout_cannot_turn() -> None:
    for gray in [numbers(0), numbers(1), numbers(2), np.zeros((1, 200), np.uint8)]:
        assert diagnose(gray).clockwise is None
    mixed = np.concatenate((numbers(), np.rot90(numbers(), 2)), axis=0)
    assert diagnose(mixed).reason == "conflict"
    assert diagnose(mixed).clockwise is None
    vertical = numbers(0)
    for i, glyph in enumerate("24573"):
        cv2.putText(vertical, glyph, (120, 60 + i * 70), cv2.FONT_HERSHEY_DUPLEX, 1.55, 0, 4)
    assert diagnose(vertical).clockwise is None
