"""Do not standardize a printed square bracket into a tortoise-shell bracket."""

import cv2
import numpy as np
import pytest

from omniocr.engines.paddle_mobile import notice_bracket_candidate, select_notice_reading


def bracket_reading(original, alts, gray):
    candidate = notice_bracket_candidate(original, gray)
    return select_notice_reading(candidate, alts)


def sample(*, square=False, missing=False):
    gray = np.full((48, 240), 255, np.uint8)
    rise = 0 if square else 4
    for side in (1, -1):
        if missing and side < 0:
            continue
        x = 60 if side > 0 else 180
        points = np.array([[x + side * 11, 6], [x, 6 + rise], [x, 41 - rise], [x + side * 11, 41]])
        cv2.polylines(gray, [points], False, 0, 2)
    return gray


ORIGINAL = "文号：测发[2024]109号"
AGREED = "文号：测发〔2024〕109号"


def test_mirrored_diagonals_and_two_complete_rereads():
    assert bracket_reading(ORIGINAL, [AGREED, AGREED], sample()) == AGREED
    assert bracket_reading(ORIGINAL, [AGREED, AGREED], sample(square=True)) is None
    assert bracket_reading(ORIGINAL, [AGREED, AGREED], sample(missing=True)) is None


@pytest.mark.parametrize(
    "alts",
    [
        [AGREED],
        [AGREED, ORIGINAL],
        ["文号：测发〔2025〕109号"] * 2,
        ["文号：测发〔2024〕108号"] * 2,
        ["文号：测发(2024)109号"] * 2,
    ],
)
def test_content_and_agreement(alts):
    assert bracket_reading(ORIGINAL, alts, sample()) is None


@pytest.mark.parametrize("line", ["金额：[2024]109号", "文号：测发[2024]109号[2024]", "文号：测发[202]109号"])
def test_not_a_single_notice_identifier(line):
    alt = line.replace("[", "〔").replace("]", "〕")
    assert bracket_reading(line, [alt, alt], sample()) is None
