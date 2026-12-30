"""400 DPI patches must cover exactly the requested part of the 200 DPI grid."""

import math
from contextlib import closing

import pypdfium2 as pdfium
import pytest
from PIL import Image, ImageChops
from reportlab.pdfgen.canvas import Canvas

from omniocr.intake.sandbox import SandboxError, run_worker

pytestmark = pytest.mark.integration


def printed(path, w, h):
    pdf = Canvas(str(path), pagesize=(w, h), invariant=1)
    pdf.setFillColorRGB(0.8, 0.75, 0.6)
    pdf.rect(0, 0, w, h, fill=True, stroke=False)
    for y in range(0, h, 11):
        pdf.setFillColorRGB(0.15, 0.22, 0.21)
        pdf.rect(0, y, w, 3, fill=True, stroke=False)
        pdf.setFillColorRGB(0.65, 0.12, 0.11)
        pdf.rect(y % 50, y, 19, 8, fill=True, stroke=False)
    pdf.showPage()
    pdf.save()


@pytest.mark.parametrize(
    "height,y,b", [(792, 368, 437), (810, 416, 487), (828, 466, 537), (846, 715, 762), (900, 715, 762)]
)
def test_fractional_pdf_margins(tmp_path, height, y, b):
    path = tmp_path / "marked.pdf"
    printed(path, 108, height)
    # Previously, rounding each point margin independently discarded two rows.
    sb = 200 / 72
    sr = 400 / 72
    assert (
        math.ceil(height * sr) - math.ceil(y / sb * sr) - math.ceil((height - b / sb) * sr) == 2 * (b - y) - 2
    )
    dst = tmp_path / "crop.png"
    data = run_worker(
        ["roi", str(path), "0", "200", "400", "11", str(y), "266", str(b), str(510 * 2 * (b - y)), str(dst)]
    )
    assert [data["width_px"], data["height_px"]] == [510, 2 * (b - y)]
    with closing(pdfium.PdfDocument(path)) as doc, closing(doc[0]) as page, Image.open(dst) as actual:
        expected = page.render(scale=sr).to_pil().convert("RGB").crop((22, 2 * y, 532, 2 * b))
        assert not ImageChops.difference(expected, actual).getbbox()


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
@pytest.mark.parametrize("pixel_turn", [True, False])
def test_outermost_half_pixel_is_white_and_not_stretched(tmp_path, turn, pixel_turn):
    path = tmp_path / "edge.pdf"
    dst = tmp_path / "edge.png"
    printed(path, 112, 148)
    with closing(pdfium.PdfDocument(path)) as doc, closing(doc[0]) as page:
        if not pixel_turn:
            page.set_rotation(turn)
        high = page.render(scale=400 / 72).to_pil().convert("RGB")
        w, h = [math.ceil(v * (200 / 72)) for v in page.get_size()]
        ref = Image.new("RGB", (2 * w, 2 * h), "white")
        ref.paste(high)
        if pixel_turn:
            ref = ref.rotate(-turn, expand=True)
    w, h = ref.width // 2, ref.height // 2
    data = run_worker(
        [
            "roi_pixel_turn" if pixel_turn else "roi",
            str(path),
            "0",
            "200",
            "400",
            "0",
            "0",
            str(w),
            str(h),
            str(4 * w * h),
            str(dst),
            str(turn),
        ]
    )
    assert data["roi_to_base"] == [[0.5, 0, 0], [0, 0.5, 0], [0, 0, 1]]
    assert data["content_domain"] == list(
        ImageChops.difference(ref, Image.new("RGB", ref.size, "white")).getbbox()
    )
    with Image.open(dst) as actual:
        assert actual.size == ref.size
        assert not ImageChops.difference(ref, actual).getbbox()


@pytest.mark.parametrize(
    "x,limit,code", [(312, 124799, "PIXEL_BUDGET_EXCEEDED"), (313, 999999, "BAD_INVOCATION")]
)
def test_new_grid_preserves_bounds(tmp_path, x, limit, code):
    path = tmp_path / "edge.pdf"
    dst = tmp_path / "edge.png"
    printed(path, 112, 148)
    with pytest.raises(SandboxError, match=code):
        run_worker(["roi", str(path), "0", "200", "400", "0", "0", str(x), "100", str(limit), str(dst)])
    assert not dst.exists()
