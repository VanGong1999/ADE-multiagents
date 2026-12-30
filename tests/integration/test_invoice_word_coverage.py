import pytest
from tests.integration.test_fusion import _cand, box

from omniocr.pipeline.runner import _conflict_reviews, reconcile

pytestmark = pytest.mark.integration


def invoice(fault=None):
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
    cells = [
        _cand(f"c{i}", "E10", value, box(10 + 200 * i, 100, 130 + 200 * i, 154))
        for i, value in enumerate(("22", "物流运输", "15", "374.83", "48.73"))
    ]
    values = ["22", "wate", "374.83", "48.73"]
    if fault == "decimal":
        values[2] = "3748.3"
    if fault == "serial":
        values[0] = "222"
    if fault == "digit":
        values[1] = "12"
    if fault == "estimated":
        cells[1].update(localization="estimated", error_bound_px=1.0)
    line = _cand("row", "E09", " ".join(values), box(20, 114, 911, 138))
    words = []
    for i, (value, col) in enumerate(zip(values, [0, 1, 3, 4], strict=True)):
        if fault == "outside" and i == 1:
            col = 2
        word = _cand(f"w{i}", "E09", value, box(20 + col * 200, 114, 111 + col * 200, 138))
        words.append(dict(word, granularity="word", parent_candidate_id="row"))
    if fault == "hidden":
        words[1]["text"] = "other"
    if fault == "attempt":
        words[2]["attempt_id"] = "old"
    rev = reconcile(
        "invoice", render, {"engines": {"0": status}}, cells + [line] + words, ["E10", "E09"], mode="audit"
    )
    return rev, [a for a in rev.pages[0].atoms if a.kind == "line"]


def test_three_exact_numbers_and_measured_words_prevent_concatenation():
    rev, lines = invoice()
    assert [a.text for a in lines] == ["22", "物流运输", "15", "374.83", "48.73"]
    assert [a.text for a in lines if "row" in a.candidate_ids] == ["22", "物流运输", "374.83", "48.73"]
    assert all(a.disposition != "accepted" for a in lines)
    assert any(c.text == "22 wate 374.83 48.73" for c in rev.candidates)
    assert sum(len(r["source_atoms"]) for r in _conflict_reviews(rev, {"page_text:0"})) == 5


@pytest.mark.parametrize("fault", ["decimal", "serial", "digit", "estimated", "outside", "hidden", "attempt"])
def test_unreliable_row_cannot_claim_the_label(fault):
    _, lines = invoice(fault)
    assert not any("row" in a.candidate_ids and "c1" in a.candidate_ids for a in lines)
