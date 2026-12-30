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


@pytest.mark.skipif(not os.environ.get("OMNIOCR_PADDLE_DIR"), reason="requires local PP-OCRv5")
@pytest.mark.parametrize("dpi", [180, 220])
def test_cny_prefix_and_exact_written_values(tmp_path: Path, dpi: int):
    p = tmp_path
    amounts = [
        ("壹万贰仟元整", "12000"),
        ("陆万叁仟伍佰元整", "63500"),
        ("捌仟玖佰元整", "8900"),
        ("柒万肆仟元整", "74000"),
        ("伍万贰仟元整", "53000"),
        ("壹万元整", "10000"),
        ("叁万捌仟元整", "38000"),
        ("贰万伍仟元整", "25000"),
    ]
    _register_font()
    pdf = p / "numbers.pdf"
    c = Canvas(str(pdf), pagesize=(595, 750), invariant=1)
    lines = []
    for i, (word, num) in enumerate(amounts):
        line = (
            ["咨询服务费用人民币", "其中不含税金额为人民币", "支付原合同价款，即人民币", "技术服务费人民币"][
                i % 4
            ]
            + word
            + "（￥"
            + num
            + "元）"
        )
        lines.append(line)
        draw_text(c, 36, 680 - i * 82, line, 14)
    c.showPage()
    c.save()
    engine = PaddleMobile(Path(os.environ["OMNIOCR_PADDLE_DIR"]))
    src = p / f"page-{dpi}.png"
    run_worker(["render", str(pdf), "application/pdf", "0", str(dpi), "25000000", str(src)])
    stream = io.BytesIO()
    with Image.open(src) as page:
        page.convert("RGB").save(stream, "JPEG", quality=80)
    with Image.open(stream) as im:
        im.save(src)
        w, h = im.size
    digest = hashlib.sha256(src.read_bytes()).hexdigest()
    res = engine.recognize(PageInput(src, w, h, dpi, 0, digest, "chi_sim"), 90)
    payload = json.loads(res.raw_payload)
    assert [r.text for r in res.observations] == lines
    assert digest == hashlib.sha256(src.read_bytes()).hexdigest()
    records = [r for r in payload["rereads"] if r.get("method") == "currency_prefix"]
    assert len(records) <= 8
    for r in records:
        if r["selected"]:
            [value] = [o.text for o in res.observations if o.polygon == [tuple(pt) for pt in r["polygon"]]]
            assert r["alternatives"] == [value, value]
            assert "人民币" not in r["original"] and "人民币" in value
