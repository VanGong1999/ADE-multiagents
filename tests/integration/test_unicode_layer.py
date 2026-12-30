"""The invisible layer must round trip independently of installed system fonts."""

import io
from contextlib import closing

import numpy as np
import pypdfium2 as pdfium
import pytest
from PIL import Image

from omniocr.exports.service import render_searchable_pdf

pytestmark = pytest.mark.integration


def test_cjk_layer_roundtrip_blocks_missing_boxes_and_empty_page():
    image = Image.new("RGB", (1000, 500), "white")
    data = io.BytesIO()
    image.save(data, format="TIFF", save_all=True, append_images=[image])
    lines = [
        "合同编号：ADE-123456",
        "含税金额 ￥1,286.50 元",
        "人民币（大写）壹仟贰佰捌拾陆元伍角",
        "".join(chr(0x4E00 + i) for i in range(109)),
        "hello <endcmap> 中文",
    ]
    atoms = []
    for i, text in enumerate(lines):
        y = 40 + i * 80
        kind = "block" if i == 3 else "line"
        atoms.append(
            dict(
                atom_id=str(i),
                kind=kind,
                text=text,
                granularity=kind,
                attributes={"text_unit": True},
                polygon=[[70, y], [875, y], [875, y + 50], [70, y + 50]],
                localization="native",
            )
        )
    atoms.extend(
        [
            dict(
                atom_id="summary",
                kind="block",
                granularity="block",
                text="不应重复",
                polygon=atoms[0]["polygon"],
                localization="native",
            ),
            dict(
                atom_id="invalid",
                kind="line",
                text="预估位置",
                granularity="line",
                polygon=atoms[1]["polygon"],
                localization="estimated",
            ),
        ]
    )
    empty = [
        dict(atom_id="none", kind="line", granularity="line", localization="unavailable", text="无框记录")
    ]
    pages = [
        dict(page_index=n, width_px=1000, height_px=500, render_artifact_id="image", atoms=items)
        for n, items in enumerate((atoms, empty))
    ]
    out, report = render_searchable_pdf({"document": {"pages": pages}}, data.getvalue(), "image/tiff")
    assert report["text_layer"] == dict(
        encoding="unicode-cid-v1",
        region_segments=1,
        placed=5,
        preserved=0,
        pages_without_coverage=[2],
        skipped_without_bbox=2,
        pages_without_added_text=[2],
    )
    with closing(pdfium.PdfDocument(out)) as doc, closing(doc[0]) as page, closing(page.get_textpage()) as tp:
        assert len(doc) == 2
        assert tp.get_text_bounded().splitlines() == lines
        assert np.asarray(page.render(scale=2).to_pil().convert("RGB")).min() == 255
        with closing(doc[1]) as blank, closing(blank.get_textpage()) as other:
            assert not other.get_text_bounded().strip()


@pytest.mark.parametrize("mode", ["native", "hybrid", "forced"])
def test_searchable_does_not_duplicate_existing_text(tmp_path, mode):
    from tests.integration.test_native_text_layer import _app, _figure, _run, generate

    sample = generate(5, pages=1, figure_jpeg=_figure() if mode == "hybrid" else None)
    app, _ = _app(tmp_path)
    try:
        _, result = _run(app, sample, **({"native_text": "off"} if mode == "forced" else {}))
        out, meta = render_searchable_pdf(result, sample.pdf, "application/pdf")
    finally:
        app.ctx.db.dispose()
    layer = meta["text_layer"]
    assert layer["placed"] == 0 and layer["preserved"] > 0
    assert layer["pages_without_added_text"] == [1] and layer["pages_without_coverage"] == []
    assert not meta["warnings"]
    with (
        closing(pdfium.PdfDocument(sample.pdf)) as src,
        closing(pdfium.PdfDocument(out)) as dst,
        closing(src[0]) as original,
        closing(dst[0]) as exported,
        closing(original.get_textpage()) as a,
        closing(exported.get_textpage()) as b,
    ):
        assert a.get_text_bounded() == b.get_text_bounded() != ""
        assert np.array_equal(original.render().to_pil(), exported.render().to_pil())


def test_searchable_matches_only_exact_text_at_the_same_position():
    from reportlab.pdfgen import canvas

    stream = io.BytesIO()
    pdf = canvas.Canvas(stream, pagesize=(300, 300))
    pdf.drawString(30, 250, "125.00")
    pdf.drawString(30, 150, "126.00")
    pdf.showPage()
    pdf.save()
    atoms = [
        dict(
            atom_id=str(y),
            kind="line",
            granularity="line",
            text="125.00",
            localization="native",
            polygon=[[25, y - 14], [100, y - 14], [100, y + 4], [25, y + 4]],
        )
        for y in (50, 150, 250)
    ]
    page = dict(
        page_index=0,
        width_px=300,
        height_px=300,
        render_artifact_id="img",
        atoms=atoms,
        page_to_px=[[1, 0, 0], [0, -1, 300], [0, 0, 1]],
    )
    out, meta = render_searchable_pdf({"document": {"pages": [page]}}, stream.getvalue(), "application/pdf")
    assert meta["text_layer"]["preserved"] == 1
    assert meta["text_layer"]["placed"] == 2
    with closing(pdfium.PdfDocument(out)) as doc, closing(doc[0]) as page, closing(page.get_textpage()) as tp:
        assert tp.get_text_bounded().count("125.00") == 3
        assert "126.00" in tp.get_text_bounded()
