from types import SimpleNamespace

import pytest

from omniocr.pipeline.runner import _verified_digit_box


def aligned(text="1", page=0, engine="E09", rect=(10, 20, 24, 48)):
    def polygon(x, y, r, b):
        return [(x, y), (r, y), (r, b), (x, b)]

    selected = polygon(14, 24, 21, 43)
    line = SimpleNamespace(
        text="1",
        kind="line",
        candidate_ids=["native", "other"],
        page_index=0,
        polygon=selected,
        attributes={},
    )
    first = SimpleNamespace(
        text="1", page_index=0, engine_id="PDF_TEXT", granularity="line", polygon=selected
    )
    other = SimpleNamespace(
        text=text, page_index=page, engine_id=engine, granularity="line", polygon=polygon(*rect)
    )
    return line, {"native": first, "other": other}


def test_use_only_aligned_digit_footprint_without_changing_citations():
    line, candidates = aligned()
    assert _verified_digit_box(line, candidates) == (10, 20, 24, 48)
    assert line.polygon[0] == (14, 24)
    line.candidate_ids = ["native"]
    assert _verified_digit_box(line, candidates) is None


@pytest.mark.parametrize(
    "change",
    [
        {"text": "7"},
        {"text": "11"},
        {"page": 1},
        {"engine": "PDF_TEXT"},
        {"rect": (21, 20, 35, 48)},
        {"rect": (0, 0, 80, 90)},
        {"rect": (5, 23, 22, 45)},
    ],
)
def test_no_extra_coverage_for_disagreement_or_unrelated_ink(change):
    assert _verified_digit_box(*aligned(**change)) is None
