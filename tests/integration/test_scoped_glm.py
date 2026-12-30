"""Operator-pinned cross-check on selected PDF pages only. No external connection."""

import json
from pathlib import Path

import pytest
from reportlab.pdfgen import canvas
from tests.conftest import _make_app
from tests.integration.test_dual_ocr import reply
from tests.integration.test_fr02_inputs import _result

from omniocr.app_context import build_context
from omniocr.cli.main import main
from omniocr.data_factory.synth import SynthDoc
from omniocr.engines.contract_glm import ContractGLM

pytestmark = pytest.mark.integration


def document(path: Path):
    pdf = canvas.Canvas(str(path), pagesize=(320, 240))
    for i in range(2):
        pdf.setFont("Helvetica", 21)
        pdf.drawString(30, 130, f"Total amount {i + 150}.00")
        pdf.showPage()
    pdf.save()
    return SynthDoc(path.read_bytes(), {})


def test_cli_selected_second_page_routed_with_cpu_fallback(tmp_path, monkeypatch, capsys):
    path = tmp_path / "review.pdf"
    doc = document(path)
    folder = tmp_path / "scope"
    assert main(["glm-scope", str(path), "--out", str(folder), "--port", "18765", "--page", "1"]) == 0
    assert json.loads(capsys.readouterr().out)["pages"] == 1
    glm = ContractGLM(folder)
    calls = []

    async def fake(png, timeout):
        assert 0 < timeout <= 90
        calls.append(len(png))
        return reply("Total amount 151.00")

    monkeypatch.setattr(glm, "_post", fake)
    monkeypatch.setattr("omniocr.engines.contract_glm._memory_available", lambda: True)
    ctx = build_context(tmp_path / "workspace", profile="authorized-existing", glm=glm)
    try:
        app = _make_app(ctx)
        job = app.submit(
            doc,
            "page-two-only",
            filename="review.pdf",
            options={
                "mode": "audit",
                "dpi": 200,
                "engines": ["E09", "E02"],
                "languages": "eng",
                "native_text": "off",
                "repair": "off",
            },
        )
        ctx.runner().run_until_idle()
        rec = _result(app, job.job_id, "recognize")
        assert set(rec["engines"]["0"]) == {"E09"}
        assert rec["engines"]["1"]["E02"]["status"] == "ok"
        assert rec["engines"]["1"]["E09"]["status"] == "ok"
        assert len(calls) == 1 and not glm.active()
        assert not ContractGLM(folder).active()
    finally:
        ctx.db.dispose()
