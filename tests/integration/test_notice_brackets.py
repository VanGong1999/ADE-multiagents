"""Read compressed notices without giving the local OCR worker any native text."""

from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path

import pytest
from PIL import Image
from reportlab.pdfgen.canvas import Canvas

from omniocr.data_factory.synth import _register_font, draw_text
from omniocr.engines.base import PageInput
from omniocr.engines.paddle_mobile import PaddleMobile
from omniocr.intake.sandbox import run_worker

pytestmark = pytest.mark.integration


@pytest.mark.skipif(not os.environ.get("OMNIOCR_PADDLE_DIR"), reason="no local PP-OCRv5")
def test_notice_square_and_angled_brackets_preserve_source(tmp_path: Path):
    _register_font()
    expected = [
        f"文号：{issuer}{left}{year}{right}{serial}号"
        for left, right in ("[]", "〔〕", "（）", "【】")
        for issuer, year, serial in (("公发", "2023", "72"), ("测试发", "2025", "308"))
    ]
    pdf = tmp_path / "notices.pdf"
    c = Canvas(str(pdf), pagesize=(595, 750), invariant=1)
    for i, line in enumerate(expected):
        draw_text(c, 70, 680 - i * 83, line, 16)
    c.showPage()
    c.save()
    render = tmp_path / "render.png"
    run_worker(["render", str(pdf), "application/pdf", "0", "180", "25000000", str(render)])
    stream = io.BytesIO()
    with Image.open(render) as page:
        page.convert("RGB").save(stream, "JPEG", quality=85)
    src = tmp_path / "input.png"
    with Image.open(stream) as image:
        image.save(src)
        w, h = image.size
    engine = PaddleMobile(Path(os.environ["OMNIOCR_PADDLE_DIR"]))
    digest = hashlib.sha256(src.read_bytes()).hexdigest()
    result = engine.recognize(PageInput(src, w, h, 180, 0, digest, "chi_sim"), 60)
    assert hashlib.sha256(src.read_bytes()).hexdigest() == digest
    assert [v.text for v in result.observations] == expected
    payload = json.loads(result.raw_payload)
    audits = [r for r in payload["rereads"] if r.get("method") == "notice_bracket_shape"]
    assert len(audits) <= 2
    for record in audits:
        if record["selected"]:
            [value] = [
                r.text for r in result.observations if r.polygon == [tuple(p) for p in record["polygon"]]
            ]
            assert record["alternatives"] == [value, value]
            assert value != record["original"]
            assert value == record["original"].replace("[", "〔").replace("]", "〕")
