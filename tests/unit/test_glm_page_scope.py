"""Deny scope changes and uncertain or out-of-budget deliveries before a second call."""

import hashlib
from datetime import UTC, datetime

import pytest

from omniocr.engines.base import EngineError, PageInput
from omniocr.engines.contract_glm import ContractGLM, Grant

pytestmark = pytest.mark.unit


def setup_scope(tmp_path):
    folder = tmp_path / "permit"
    folder.mkdir(mode=0o700)
    path = tmp_path / "image.png"
    path.write_bytes(b"\x89PNG\r\n\x1a\npage")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    now = int(datetime.now(UTC).timestamp())
    grant = Grant(
        scope="internal:glm-ocr:single-raster-v1",
        port=18765,
        starts=now,
        expires=now + 120,
        pages={"a" * 64: {"1": digest, "2": "b" * 64}},
    )
    (folder / "permit.json").write_text(grant.model_dump_json())
    return ContractGLM(folder), PageInput(path, 100, 150, 200, 1, "a" * 64, "chi_sim")


@pytest.mark.parametrize(
    "change", ["source", "index", "bytes", "time", "port", "disabled", "memory", "variant"]
)
def test_deny_before_dispatch(tmp_path, monkeypatch, change):
    from dataclasses import replace

    provider, page = setup_scope(tmp_path)
    monkeypatch.setattr("omniocr.engines.contract_glm._memory_available", lambda: change != "memory")
    if change == "source":
        page = replace(page, source_sha256="f" * 64)
    if change == "index":
        page = replace(page, page_index=2)
    if change == "variant":
        page = replace(page, input_variant="rotated")
    if change == "bytes":
        page.image_path.write_bytes(b"changed")
    if change == "time":
        provider.path.write_text("{}")
    if change == "port":
        provider.path.write_text(provider.path.read_text().replace("18765", "19991"))
    if change == "disabled":
        provider.stop.touch()

    async def fail(*args):
        pytest.fail("attempted external effect")

    monkeypatch.setattr(provider, "_post", fail)
    with pytest.raises(EngineError):
        provider.recognize(page, 10)
    assert not provider.ledger.exists() or provider.ledger.stat().st_size == 0


def test_ambiguous_delivery_stops_scope_and_is_not_retried(tmp_path, monkeypatch):
    provider, page = setup_scope(tmp_path)
    monkeypatch.setattr("omniocr.engines.contract_glm._memory_available", lambda: True)

    async def timeout(*args):
        raise TimeoutError()

    monkeypatch.setattr(provider, "_post", timeout)
    with pytest.raises(EngineError, match="ENGINE_TIMEOUT"):
        provider.recognize(page, 10)
    assert provider.stop.exists()
    assert not ContractGLM(provider.folder).active()
    provider.stop.unlink()
    with pytest.raises(EngineError, match="ENGINE_DISABLED"):
        ContractGLM(provider.folder).recognize(page, 10)
    assert provider.ledger.stat().st_size == 65
