"""No digits or transcription are supplied to the print-shape recognizer."""

from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFont
from tools.score_cny_engines import labels

from omniocr.engines import cny_glyphs as glyph
from omniocr.repair.written import verified_reading


def sample(line):
    image = Image.new("L", (820, 74), 255)
    # Prefer Noto Sans CJK, then use a locally available face from the same decoder.
    faces = (glyph.FONTS[1], *glyph.FONTS)
    path, index = next(face for face in faces if Path(face[0]).is_file())
    font = ImageFont.truetype(path, 42, index=index)
    ImageDraw.Draw(image).text((16, 3), line, font=font, fill=0)
    return np.asarray(image)


@pytest.mark.parametrize(
    "line", ["金额小写：壹万元整", "金额大写：喜万元整", "金额大写：10000.00", "合同编号：壹万元整", ""]
)
def test_ineligible_print_or_confuser_abstains(line):
    assert glyph.read(sample(line)) is None


def test_no_templates_no_guess(monkeypatch):
    line = "金额大写：壹万元整"
    pixels = sample(line)
    result = glyph.read(pixels)
    assert result and result[0] == line
    monkeypatch.setattr(glyph, "templates", lambda: ())
    assert glyph.read(pixels) is None


def test_evidence_requires_the_same_label_box_and_decoder():
    source = "金额大写:喜万元整"
    box = (1, 2, 11, 12)
    candidate = {
        "engine_version": glyph.VERSION,
        "granularity": "line",
        "text": "金额大写：壹万元整",
        "polygon": [(1, 2), (11, 2), (11, 12), (1, 12)],
    }
    assert verified_reading(source, box, candidate) == ("壹万元整", "10000.00")
    assert not verified_reading("合同金额大写:喜万元整", box, candidate)
    assert not verified_reading(source, (1, 8, 11, 18), candidate)
    assert not verified_reading(source, box, candidate | {"engine_version": "other"})
    assert not verified_reading(source, box, candidate | {"text": "金额大写：壹元壹元"})


def test_benchmark_never_picks_among_repeated_labels():
    line = "金额大写：壹万元整"
    assert labels([line]) == {"words": "壹万元整"}
    assert labels([line, line]) == {}
    assert labels([line, "金 额 大 写 : "]) == {}
    assert labels(["参考" + line]) == {}
