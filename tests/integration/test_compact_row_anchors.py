"""Word geometry narrows coverage, never OCR votes or review requirements."""

import pytest
from tests.integration.test_fusion import _cand, box

from omniocr.pipeline.runner import _conflict_reviews, reconcile

pytestmark = pytest.mark.integration


def fused(*, corrupt=None, text="11配送>3,181.20 413.56"):
    render = {
        "source_sha256": "a" * 64,
        "pages": [
            dict(
                index=0,
                artifact_id="a",
                sha256="b" * 64,
                width_px=1250,
                height_px=320,
                dpi=200,
                content_class="content",
            )
        ],
    }
    status = {
        "E09": {"status": "ok", "lineage": "tesseract"},
        "E10": {"status": "ok", "lineage": "ppocrv5-mobile"},
    }
    cells = []
    for row in range(3):
        for col, value in enumerate((str(row + 10), "配送", "2", "3,181.20", "413.56")):
            top = 70 + row * 60
            cells.append(
                _cand(f"cell-{row}-{col}", "E10", value, box(10 + 220 * col, top, 110 + 220 * col, top + 48))
            )
    line = _cand("tall", "E09", text, box(12, 76, 980, 232))
    words = []
    for i, value in enumerate(("11", "配送", ">", "3,181.20", "413.56")):
        bounds = (76, 232) if i == 2 else (144, 164)
        word = _cand(f"w{i}", "E09", value, box(12 + i * 220, bounds[0], 100 + i * 220, bounds[1]))
        words.append(dict(word, granularity="word", parent_candidate_id="tall"))
    if corrupt == "second_line":
        words[1]["polygon"] = box(232, 84, 320, 104)
    elif corrupt == "other_attempt":
        words[0]["attempt_id"] = "different"
    elif corrupt == "mismatch":
        words[1]["text"] = "其他"
    elif corrupt == "lineage":
        status["E10"]["lineage"] = "unknown"
    elif corrupt == "boundary":
        words[0]["text"] = "12"
    rev = reconcile(
        "invoice", render, {"engines": {"0": status}}, cells + [line] + words, ["E10", "E09"], mode="audit"
    )
    members = [a for a in rev.pages[0].atoms if a.kind == "line" and "tall" in a.candidate_ids]
    return rev, members


def test_limit_oversized_observation_without_suppressing_quantity_mismatch():
    rev, members = fused()
    assert [a.candidate_ids[0] for a in members] == [f"cell-1-{k}" for k in range(5)]
    candidate = next(c for c in rev.candidates if c.candidate_id == "tall")
    assert candidate.polygon == box(12, 76, 980, 232) and ">" in candidate.text
    assert members[2].text == "2" and all(a.disposition != "accepted" for a in members)
    required = _conflict_reviews(rev, {"page_text:0"})
    assert sum(len(group["source_atoms"]) for group in required) == 15


@pytest.mark.parametrize("case", ["second_line", "other_attempt", "mismatch", "lineage", "boundary"])
def test_keep_ambiguous_spanning_reading_when_words_are_unreliable(case):
    _, members = fused(
        corrupt=case, text="12配送>3,181.20 413.56" if case == "boundary" else "11配送>3,181.20 413.56"
    )
    assert len(members) > 5
