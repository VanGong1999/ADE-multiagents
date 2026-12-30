from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from omniocr.data_factory.synth import generate
from omniocr.engines.base import EngineError, EngineErrorCode, PageInput
from omniocr.engines.fixture import FixtureFaults, SyntheticFixtureProvider
from omniocr.engines.tesseract import TesseractCliProvider, parse_tsv
from omniocr.intake.sandbox import run_worker

pytestmark = pytest.mark.contract

HEADER = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"


def test_tsv_lines_words_and_native_scores() -> None:
    tsv = HEADER + (
        "4\t1\t1\t1\t1\t0\t10\t20\t200\t30\t-1\t\n"
        "5\t1\t1\t1\t1\t1\t10\t20\t60\t30\t91.5\t合同编号\n"
        "5\t1\t1\t1\t1\t2\t80\t20\t50\t30\t-1\tHT\n"
        "5\t1\t1\t1\t1\t3\t140\t20\t70\t30\t88\t2026\n"
        "4\t1\t1\t1\t2\t0\t10\t60\t50\t30\t-1\t\n"
    )
    obs = parse_tsv(tsv)
    assert [o.granularity for o in obs] == ["line", "word", "word", "word"]
    assert obs[0].text == "合同编号HT 2026" and obs[0].native_scores == []
    assert obs[1].native_scores == [("tesseract_word_conf", 91.5, "tesseract_conf_0_100")]
    assert obs[2].native_scores == []  # -1 means "no score", never 0
    assert all(o.parent_index == 0 for o in obs[1:])


def test_mixed_language_spacing_uses_visible_word_gaps() -> None:
    words = [
        ("数量", 0, 40),
        ("250", 52, 30),
        ("件", 83, 20),
        ("单价", 107, 40),
        ("12.00", 159, 50),
        ("元", 210, 20),
    ]
    tsv = HEADER + "4\t1\t1\t1\t1\t0\t0\t0\t230\t24\t-1\t\n"
    for i, (text, left, width) in enumerate(words, 1):
        tsv += f"5\t1\t1\t1\t1\t{i}\t{left}\t0\t{width}\t24\t95\t{text}\n"
    assert parse_tsv(tsv)[0].text == "数量250件单价12.00元"
    line, *tokens = parse_tsv(tsv, mixed_spacing=True)
    assert line.text == "数量 250件单价 12.00元"
    assert [token.text for token in tokens] == [text for text, _, _ in words]


@pytest.mark.parametrize(("text", "left"), [("X", 20), ("20", 70)])
def test_mixed_join_requires_an_unambiguous_word_and_word_sized_gap(text, left) -> None:
    tsv = HEADER + (
        "4\t1\t1\t1\t1\t0\t0\t0\t100\t20\t-1\t\n"
        f"5\t1\t1\t1\t1\t1\t0\t0\t10\t20\t50\t{text}\n"
        f"5\t1\t1\t1\t1\t2\t{left}\t0\t20\t20\t80\t方\n"
    )
    assert parse_tsv(tsv, mixed_spacing=True)[0].text == text + "方"


def test_tsv_malformed() -> None:
    with pytest.raises(EngineError) as exc:
        parse_tsv("garbage\n1\t2\n")
    assert exc.value.code is EngineErrorCode.MALFORMED
    with pytest.raises(EngineError):
        parse_tsv(HEADER + "x\t1\t1\t1\t1\t1\t0\t0\t1\t1\t1\ta\n")


def test_fixture_faults(tmp_path: Path) -> None:
    doc = generate(3)
    (tmp_path / f"{doc.sha256}.json").write_text(__import__("json").dumps(doc.ground_truth))
    page = PageInput(tmp_path / "x.png", 1654, 2339, 200, 0, doc.sha256, "eng")
    ok = SyntheticFixtureProvider(tmp_path).recognize(page, 1)
    assert ok.scope == "mock" and len(ok.observations) == len(doc.ground_truth["pages"][0]["lines"])
    first = ok.observations[0].polygon
    assert (
        first is not None and abs(first[0][0] - 72 * 1654 / doc.ground_truth["pages"][0]["width_pt"]) < 1e-6
    )
    trunc = SyntheticFixtureProvider(tmp_path, FixtureFaults(truncate_lines=2)).recognize(page, 1)
    assert len(trunc.observations) == 2
    for faults, code in [
        (FixtureFaults(timeout=True), EngineErrorCode.TIMEOUT),
        (FixtureFaults(malformed=True), EngineErrorCode.MALFORMED),
    ]:
        with pytest.raises(EngineError) as exc:
            SyntheticFixtureProvider(tmp_path, faults).recognize(page, 1)
        assert exc.value.code is code
    with pytest.raises(EngineError):
        SyntheticFixtureProvider(tmp_path).recognize(
            PageInput(page.image_path, 1, 1, None, 0, "0" * 64, "eng"), 1
        )


def test_tesseract_rejects_language_injection(tmp_path: Path) -> None:
    with pytest.raises(EngineError) as exc:
        TesseractCliProvider().recognize(
            PageInput(tmp_path / "x.png", 1, 1, None, 0, "s", "eng; rm -rf /"), 5
        )
    assert exc.value.code is EngineErrorCode.CONFIG


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("tesseract") is None, reason="tesseract not installed")
def test_tesseract_offline_real_on_synthetic_page(tmp_path: Path) -> None:
    doc = generate(21)
    pdf = tmp_path / "d.pdf"
    pdf.write_bytes(doc.pdf)
    png = tmp_path / "p.png"
    meta = run_worker(["render", str(pdf), "application/pdf", "0", "200", "25000000", str(png)])
    res = TesseractCliProvider().recognize(
        PageInput(png, meta["width_px"], meta["height_px"], meta["dpi"], 0, doc.sha256, "chi_sim+eng"), 60
    )
    version = subprocess.run(
        ["tesseract", "--version"], text=True, capture_output=True, check=True, timeout=10
    )
    installed = (version.stdout or version.stderr).splitlines()[0].strip()
    assert installed.startswith(("tesseract 4.", "tesseract 5."))
    assert res.scope == "offline_real" and res.engine_version == installed
    lines = [o for o in res.observations if o.granularity == "line"]
    assert lines and all(o.polygon is not None for o in lines)
    text = "".join(o.text for o in lines)
    assert doc.ground_truth["fields"]["party_a"][:2] in text or "合同" in text


def test_visible_separator_overrides_overlapping_boxes_without_changing_raw_words() -> None:
    import numpy as np

    from omniocr.engines.ink_spacing import InkSpacing

    tsv = HEADER + (
        "4\t1\t1\t1\t1\t0\t0\t0\t120\t24\t-1\t\n"
        "5\t1\t1\t1\t1\t1\t0\t0\t54\t24\t86\t采购\n"
        "5\t1\t1\t1\t1\t2\t51\t0\t69\t24\t70\tPurchase\n"
    )
    gray = np.full((24, 120), 255, dtype=np.uint8)
    gray[6:15, :47] = gray[6:15, 57:] = 0
    original = parse_tsv(tsv, mixed_spacing=True)
    assert original[0].text == "采购Purchase"
    spacing = InkSpacing(gray)
    visual = parse_tsv(tsv, mixed_spacing=True, ink=spacing)
    assert visual[0].text == "采购 Purchase" and not visual[0].native_scores
    assert visual[1:] == original[1:]
    assert parse_tsv(tsv, mixed_spacing=True, ink=spacing) == original  # pixel budget
    assert parse_tsv(tsv, mixed_spacing=True, ink=InkSpacing(gray[:, :80])) == original
    gray[6:15, 47:57] = 0
    assert parse_tsv(tsv, mixed_spacing=True, ink=InkSpacing(gray)) == original


@pytest.mark.parametrize("text", ["1.25", "采购合同", "金额:120", "合同编号", "半123"])
def test_visual_spacing_does_not_split_numeric_tokens_or_ordinary_han(text: str) -> None:
    import numpy as np

    from omniocr.engines.ink_spacing import InkSpacing

    tsv = HEADER + (
        "4\t1\t1\t1\t1\t0\t0\t0\t120\t24\t-1\t\n"
        f"5\t1\t1\t1\t1\t1\t0\t0\t54\t24\t86\t{text[:-2]}\n"
        f"5\t1\t1\t1\t1\t2\t51\t0\t69\t24\t70\t{text[-2:]}\n"
    )
    gray = np.full((24, 120), 255, dtype=np.uint8)
    gray[6:15, :47] = gray[6:15, 57:] = 0
    assert parse_tsv(tsv, mixed_spacing=True, ink=InkSpacing(gray)) == parse_tsv(tsv, mixed_spacing=True)


def test_decimal_digit_check_needs_decimal_and_reserves_currency() -> None:
    import numpy as np

    from omniocr.engines.amount_check import excess_glyphs

    line = np.full((20, 110), 255, dtype=np.uint8)
    for x in (0, 14, 28, 42, 56, 78, 92):
        line[:, x : x + 10] = 0
        line[2:-2, x + 2 : x + 8] = 255
    assert not excess_glyphs(line, 5)
    line[16:, 69:73] = 0
    assert excess_glyphs(line, 5)
    assert not excess_glyphs(line, 6)
    assert not excess_glyphs(line, 7)
    assert not excess_glyphs(line[::-1], 5)
    assert not excess_glyphs(line[::2], 5)
