from __future__ import annotations

import pypdfium2 as pdfium
import pytest

from omniocr.data_factory.synth import UnrenderableText, font_runs, generate

pytestmark = pytest.mark.unit


def _page_texts(pdf: bytes) -> list[str]:
    doc = pdfium.PdfDocument(pdf)
    try:
        return [doc[i].get_textpage().get_text_bounded() for i in range(len(doc))]
    finally:
        doc.close()


@pytest.mark.parametrize("seed,pages,injection", [(1000, 1, False), (7, 3, True)])
def test_text_layer_matches_ground_truth(seed: int, pages: int, injection: bool) -> None:
    doc = generate(seed, pages=pages, injection=injection)
    texts = _page_texts(doc.pdf)
    for gp, text in zip(doc.ground_truth["pages"], texts, strict=True):
        flat = "".join(text.split())
        for line in gp["lines"]:
            assert "".join(line["text"].split()) in flat


def test_runs_use_covering_fonts_and_reject_unknown() -> None:
    runs = font_runs("合同编号：HT-2025 ¥1")
    assert runs == [("OmniSynthCJK", "合同编号："), ("OmniSynthLatin", "HT-2025 ¥1")]
    assert "".join(r for _, r in runs) == "合同编号：HT-2025 ¥1"
    with pytest.raises(UnrenderableText):
        font_runs("\U0010fffd")


def test_lines_stay_inside_page() -> None:
    doc = generate(7, pages=2, injection=True)
    for gp in doc.ground_truth["pages"]:
        for line in gp["lines"]:
            x0, y0, x1, y1 = line["bbox_pt"]
            assert 0 <= x0 < x1 <= gp["width_pt"] - 72 + 1e-6 and 0 <= y0 < y1 <= gp["height_pt"]
