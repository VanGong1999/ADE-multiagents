"""A real 300 DPI scan may exceed the GLM payload ceiling. Only a small verified crop may leave."""

import hashlib
import random
import struct
from dataclasses import replace

import pytest
from PIL import Image
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas
from tests.integration.test_dual_ocr import reply

from omniocr.engines.base import EngineError, PageInput
from omniocr.engines.contract_glm import ContractGLM, create_scope
from omniocr.engines.glm import MAX_BYTES
from omniocr.intake.sandbox import run_worker

pytestmark = pytest.mark.integration


def test_large_original_small_request(tmp_path, monkeypatch):
    pdf = tmp_path / "scan.pdf"
    width, height = 1800, 2000
    doc = Canvas(str(pdf), pagesize=(width * 72 / 300, height * 72 / 300), invariant=1)
    # Random RGB simulates an incompressible background, independent of fonts and OCR.
    noise = Image.frombytes("RGB", (width, height), random.Random(81).randbytes(width * height * 3))
    doc.drawImage(ImageReader(noise), 0, 0, width * 72 / 300, height * 72 / 300)
    doc.save()
    root = tmp_path / "limited"
    with pytest.raises(ValueError, match="GLM input limit"):
        create_scope(root, [pdf], 18765, [], 5, dpi=300)
    assert not root.exists()
    grant = create_scope(root, [pdf], 18765, [], 5, dpi=300, price_bands=True)
    src = tmp_path / "render.png"
    run_worker(["render", str(pdf), "application/pdf", "0", "300", "25000000", str(src)])
    data = src.read_bytes()
    assert len(data) > MAX_BYTES
    source = hashlib.sha256(pdf.read_bytes()).hexdigest()
    sha = hashlib.sha256(data).hexdigest()
    assert grant.pages[source]["0"] == sha
    glm = ContractGLM(root)
    assert not glm.permits_input(0, source, sha) and glm.permits_band(0, source, sha)
    sent = []

    async def mock(png, timeout):
        sent.append(png)
        return reply("合同价格为人民币（大写）壹万元整（￥10,000.00）（含税）")

    monkeypatch.setattr(glm, "_post", mock)
    monkeypatch.setattr("omniocr.engines.contract_glm._memory_available", lambda: True)
    size = struct.unpack(">II", data[16:24])
    band = tmp_path / "crop.png"
    roi = (0, 200, size[0], 520)
    run_worker(["crop", str(src), *map(str, roi), "none", "25000000", str(band)])
    page = PageInput(band, size[0], 320, 300, 0, source, "chi_sim", roi=roi, page_size=size)
    with pytest.raises(EngineError):
        glm.recognize_band(page, data[:-1], 5)
    with pytest.raises(EngineError):
        glm.recognize_band(replace(page, image_path=src), data, 5)
    with pytest.raises(EngineError):
        glm.recognize(replace(page, roi=None, image_path=src, height_px=size[1]), 5)
    assert not sent
    glm.recognize_band(page, data, 5)
    assert sent == [band.read_bytes()] and len(sent[0]) <= MAX_BYTES
