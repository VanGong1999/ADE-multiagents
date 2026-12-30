"""Build the original, invisible text-layer metrics with fonttools 4.69.1 (build-time only)."""

from pathlib import Path

from fontTools.fontBuilder import FontBuilder  # type: ignore[import-not-found]
from fontTools.pens.ttGlyphPen import TTGlyphPen  # type: ignore[import-not-found]


def build(path: Path) -> None:
    # Never painted. A uniform em box lets readers highlight an OCR line even
    # when the host has no fonts for its script. PDF ToUnicode owns the text.
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder([".notdef", "marker"])
    fb.setupCharacterMap({0x25A0: "marker"})
    pen = TTGlyphPen(None)
    pen.moveTo((0, 0))
    for xy in [(0, 900), (1000, 900), (1000, 0)]:
        pen.lineTo(xy)
    pen.closePath()
    fb.setupGlyf({".notdef": TTGlyphPen(None).glyph(), "marker": pen.glyph()})
    fb.setupHorizontalMetrics({".notdef": (1000, 0), "marker": (1000, 0)})
    fb.setupHorizontalHeader(ascent=900, descent=-100)
    fb.setupNameTable({"familyName": "OmniOCR Metrics", "styleName": "Regular", "psName": "OmniOCRMetrics"})
    fb.setupOS2(sTypoAscender=900, sTypoDescender=-100, usWinAscent=900, usWinDescent=100, fsType=0)
    fb.setupPost()
    fb.font.recalcTimestamp = False
    fb.font["head"].created = fb.font["head"].modified = 3786912000
    fb.save(path)


if __name__ == "__main__":
    build(Path(__file__).resolve().parents[1] / "src/omniocr/intake/ocr_metrics.ttf")
