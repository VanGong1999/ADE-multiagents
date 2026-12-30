"""Do not let digits, a logo or an inconsistent handoff select an OCR language."""

import cv2
import numpy as np
import pytest
from pydantic import ValidationError

from omniocr.agent_runtime.handoffs import PageAnalysis
from omniocr.cv.print_script import diagnose
from omniocr.domain.script import LanguagePatch, ScriptReport, decision

pytestmark = pytest.mark.unit


def render(text, lines=6):
    page = np.full((720, 1100, 3), 255, dtype=np.uint8)
    for i in range(lines):
        cv2.putText(page, text, (20, 66 + i * 92), cv2.FONT_HERSHEY_SIMPLEX, 1.45, (0, 0, 0), 3)
    return page


@pytest.mark.parametrize(
    "caption,lines", [("", 1), ("1234567890 987654321", 6), ("Supplier receipt", 1), ("AAAAA AAAAA AAAAA", 6)]
)
def test_no_strong_english_signal(caption, lines):
    assert diagnose(render(caption, lines)).language == "chi_sim"


def test_latin_threshold_and_complexity_limits():
    assert diagnose(render("Purchase receipt supplier")).language == "eng"
    assert decision(100, 21, 100, 16, 5) == "mixed"
    assert decision(100, 13, 60, 16, 5) == "mixed"
    assert decision(100, 2, 33, 16, 5) == "mixed"
    assert decision(100, 2, 50, 16, 3) == "insufficient"
    noisy = render("")
    noisy[::4, ::4] = 0
    assert diagnose(noisy).reason == "complex"


def test_report_language_bound_to_observations_and_strategy():
    report = diagnose(render("Purchase receipt supplier")).model_dump()
    for edit in (
        {"components": 1},
        {"reason": "mixed"},
        {"language": "chi_sim"},
        {"reason": "complex"},
        {"method": "future"},
        {"votes": True},
    ):
        with pytest.raises(ValidationError):
            ScriptReport.model_validate(report | edit)
    analysis = dict(
        language="eng",
        script=report,
        page_class="scanned",
        layer=None,
        layer_enabled=False,
        width_px=1100,
        height_px=720,
        dpi=None,
        requested_dpi=200,
        controls=False,
        content="content",
        stats={},
        strategy="standard",
    )
    PageAnalysis.model_validate(analysis)
    for edit in (
        {"strategy": "native"},
        {"manual_language": True},
        {"language": "chi_sim"},
        {"script": None, "language": None, "manual_language": True},
    ):
        with pytest.raises(ValidationError):
            PageAnalysis.model_validate(analysis | edit)


@pytest.mark.parametrize(
    "pages", [{}, {"-2": "eng"}, {"01": "eng"}, {"1": "eng+chi_sim"}, {"0": "auto"}, {"1000000": "eng"}]
)
def test_language_changes_require_canonical_indices_and_values(pages):
    with pytest.raises(ValidationError):
        LanguagePatch(pages=pages)
