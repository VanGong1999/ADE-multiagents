"""Use real PDFium font rectangles, including the low baseline of underscore glyphs."""

import io
import json

import pypdfium2 as pdf
import pytest
from reportlab.pdfgen.canvas import Canvas

from omniocr.data_factory.synth import draw_text
from omniocr.intake.sandbox_worker import _text_layer

pytestmark = pytest.mark.integration


def native_rows(tmp_path, lines):
    stream = io.BytesIO()
    doc = Canvas(stream, pagesize=(720, 451), invariant=1)
    for x, y, text, size in lines:
        draw_text(doc, x, y, text, size)
    doc.showPage()
    doc.save()
    stream.seek(0)
    source = pdf.PdfDocument(stream)
    page = source[0]
    path = tmp_path / "layer"
    try:
        _text_layer(page, [[1, 0, 0], [0, -1, 451], [0, 0, 1]], str(path))
        return json.loads((tmp_path / "layer.text.json").read_text())["lines"]
    finally:
        page.close()
        source.close()


@pytest.mark.parametrize("count,size", [(1, 11), (3, 14), (7, 15), (12, 17)])
def test_ruled_cny_forms(tmp_path, count, size):
    blank = "_" * count
    texts = [
        "2.7 合同价格为人民币（大写）" + blank + "伍万捌仟柒佰元整",
        "（￥58,700.00）（含税），其中，不含税价格人民币" + blank + "伍万",
    ]
    rows = native_rows(tmp_path, [(25, 338 - i * 36, t, size) for i, t in enumerate(texts)])
    assert [row["text"] for row in rows] == texts
    assert rows[0]["polygon"][2][1] < rows[1]["polygon"][0][1]
    assert rows[1]["polygon"][2][0] > 25 + size * 21


@pytest.mark.parametrize(
    "lead,tail,blank",
    [
        ("甲方", "乙方", "___"),
        ("人民币", "美元", "___"),
        ("人民币", "伍万", "_" * 13),
    ],
)
def test_no_unrelated_form_join(tmp_path, lead, tail, blank):
    rows = native_rows(tmp_path, [(34, 311, lead + blank + tail, 15)])
    assert not any(lead in row["text"] and tail in row["text"] for row in rows)


@pytest.mark.parametrize("x,y", [(272, 311), (105, 281)])
def test_distinct_rows_and_columns(tmp_path, x, y):
    rows = native_rows(tmp_path, [(34, 311, "人民币___", 15), (x, y, "壹万元整", 15)])
    assert [r["text"] for r in rows] == ["人民币", "___", "壹万元整"]


@pytest.mark.parametrize("text", ["人民币___50000", "人民币_x_叁万"])
def test_normal_height_latin_run_preserved(tmp_path, text):
    # These are ordinary mixed font runs of full letter height. They must
    # preserve the exact literal including all underscores, without trimming.
    rows = native_rows(tmp_path, [(34, 311, text, 15)])
    assert [r["text"] for r in rows] == [text]


@pytest.mark.parametrize("mark,tail", [("___", "50000"), ("_._", "叁万")])
def test_separate_low_mark(tmp_path, mark, tail):
    # Distinct PDF text objects put the rule in its own low rectangle.
    from omniocr.data_factory.synth import text_width

    pos = 34 + text_width("人民币", 15)
    rows = native_rows(
        tmp_path, [(34, 311, "人民币", 15), (pos, 311, mark, 15), (pos + text_width(mark, 15), 311, tail, 14)]
    )
    assert [r["text"] for r in rows] == ["人民币", mark, tail]
