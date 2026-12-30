"""Exercise both adapters from intake with synthetic wire fixtures, never live services."""

import hashlib
import io
import json
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from tests.conftest import _make_app
from tests.integration.test_fr02_inputs import _result
from tests.integration.test_mineru import pin, response

from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.data_factory.synth import SynthDoc
from omniocr.engines.base import EngineError
from omniocr.engines.glm import GLMProvider, parse_transcription
from omniocr.engines.mineru import MinerUProvider
from omniocr.intake.sandbox import run_worker

pytestmark = pytest.mark.integration


def reply(text="示例", **fields):
    msg = {"role": "assistant", "content": text, "tool_calls": [], **fields}
    return json.dumps(
        {
            "model": "glm-ocr",
            "object": "chat.completion",
            "choices": [{"index": 0, "message": msg, "finish_reason": "stop"}],
        }
    ).encode()


def test_without_physical_dpi_uses_pdf_geometry_only(tmp_path):
    page = replace(pin(tmp_path), dpi=None)
    allowed = {page.source_sha256: hashlib.sha256(page.image_path.read_bytes()).hexdigest()}

    def submit(body, seconds):
        assert body.startswith(b"%PDF")
        return response(page_size=[int(page.width_px * 72 / 200), int(page.height_px * 72 / 200)])

    out = MinerUProvider(submit, allowed, lambda: True).recognize(page, 10)
    assert page.dpi is None and out.observations[0].polygon[0] == pytest.approx(
        (20 * 200 / 72, 10 * 200 / 72)
    )


@pytest.mark.parametrize("different", [False, True])
def test_dual_image_exact_scope_and_unlocated_glm(tmp_path, different):
    buf = io.BytesIO()
    Image.new("RGB", (768, 1086), "white").save(buf, format="PNG")
    source = tmp_path / "test.png"
    source.write_bytes(buf.getvalue())
    doc = SynthDoc(buf.getvalue(), {})
    out = tmp_path / "render.png"
    run_worker(["render", str(source), "image/png", "0", "200", "25000000", str(out)])
    allowed = {doc.sha256: hashlib.sha256(out.read_bytes()).hexdigest()}
    calls = []

    def miner(body, timeout):
        calls.append("E01")
        return response(page_size=[276, 390])

    def glm(body, timeout):
        calls.append("E02")
        assert body["stream"] is False and body["model"] == "glm-ocr"
        return reply("示例9" if different else "示例")

    enabled = True
    ctx = build_context(
        tmp_path / "var",
        mineru=MinerUProvider(miner, allowed, lambda: True),
        glm=GLMProvider(glm, allowed, lambda: enabled),
    )
    app = _make_app(ctx)
    job = app.submit(
        doc,
        "dual",
        filename="input.png",
        options={
            "engines": ["E01", "E02"],
            "native_text": "off",
            "repair": "off",
            "mode": "accurate",
            "dpi": 200,
        },
    )
    ctx.runner().run_until_idle()
    assert calls == ["E01", "E02"]
    rec = _result(app, job.job_id, "recognize")
    assert rec["routes"]["0"]["waves"] == [["E01"], ["E02"]]
    assert all(r["status"] == "ok" for r in rec["engines"]["0"].values())
    join = _result(app, job.job_id, "reconcile")["joins"]
    evidence = next(j for j in join if j["join_kind"] == "independent_evidence")
    if different:
        assert not evidence["accepted"]
        assert {"target": "page_text:0", "reason": "conflict"} in evidence["uncertain"]
    else:
        assert evidence["accepted"] == ["page_text:0"]
    with TestClient(create_app(ctx)) as client:
        for enabled in (True, False):
            engines = client.get(
                "/api/v1/engines", headers={"Authorization": f"Bearer {app.a.api_key}"}
            ).json()["engines"]
            assert next(e for e in engines if e["id"] == "E02")["provider_loaded"] is enabled
    assert calls == ["E01", "E02"]
    text = next(iter(parse_transcription(reply()).observations))
    assert text.polygon is None and not text.native_scores


@pytest.mark.parametrize("bad", ["empty", "tool", "length", "role", "wrong_model", "double"])
def test_glm_malformed_response_is_rejected(bad):
    doc = json.loads(reply())
    c = doc["choices"][0]
    if bad == "empty":
        c["message"]["content"] = " "
    if bad == "tool":
        c["message"]["tool_calls"] = [{"name": "read"}]
    if bad == "role":
        c["message"]["role"] = "tool"
    if bad == "wrong_model":
        doc["model"] = "different"
    if bad == "length":
        c["finish_reason"] = "length"
    if bad == "double":
        doc["choices"].append(c)
    with pytest.raises(EngineError):
        parse_transcription(json.dumps(doc).encode())


@pytest.mark.parametrize("invalid", [0, True, -20, 601])
def test_invalid_explicit_dpi_never_uses_geometry_fallback(tmp_path, invalid):
    from omniocr.engines.mineru import raster_pdf

    page = replace(pin(tmp_path), dpi=invalid)
    with pytest.raises(EngineError):
        raster_pdf(page.image_path.read_bytes(), page)


def test_pair_preset_reaches_both_providers_even_on_native_pdf(tmp_path):
    """Explicit cross-check should not disappear behind a reliable PDF text layer."""
    from omniocr.data_factory.receipt import purchase_receipt

    doc = purchase_receipt(903)
    pdf = tmp_path / "original.pdf"
    pdf.write_bytes(doc.pdf)
    png = tmp_path / "raster.png"
    run_worker(["render", str(pdf), "application/pdf", "0", "120", "25000000", str(png)])
    with Image.open(png) as image:
        assert image.width * image.height <= 2_000_000
        size = [int(i * 72 / 120) for i in image.size]
    allowed = {doc.sha256: hashlib.sha256(png.read_bytes()).hexdigest()}
    calls = []

    def miner(body, timeout):
        calls.append("E01")
        return response(page_size=size)

    def glm(body, timeout):
        calls.append("E02")
        return reply()

    ctx = build_context(
        tmp_path / "pair",
        mineru=MinerUProvider(miner, allowed, lambda: True),
        glm=GLMProvider(glm, allowed, lambda: True),
    )
    app = _make_app(ctx)
    params = {"engines": ["E01", "E02"], "mode": "accurate", "dpi": 120, "repair": "off"}
    # Match the current authorized profile default without enabling any transport.
    ctx.intake.profile = ctx.intake.profile.model_copy(update={"native_text": "auto"})
    job = app.submit(doc, "dual-pdf", options=params)
    ctx.runner().run_until_idle()
    route = _result(app, job.job_id, "recognize")["routes"]["0"]
    assert route["analysis"]["layer"] == "trusted"
    assert calls == ["E01", "E02"]
    assert route["waves"] == [["E01"], ["E02"]]
    assert not route["analysis"]["layer_enabled"]
    assert (
        ctx.intake.normalize_options(params | {"native_text": "auto"}, app.a.scope)["native_text"] == "auto"
    )
    ctx.db.dispose()
