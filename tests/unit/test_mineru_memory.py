"""Show pressure before transfer without replacing the worker-side check."""

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from omniocr.api.app import create_app
from omniocr.engines.base import EngineError, EngineErrorCode
from omniocr.engines.mineru4 import MinerU4


def test_memory_readiness_changes_and_worker_still_refuses(app, monkeypatch):
    provider = object.__new__(MinerU4)
    memory = SimpleNamespace(available=6 * 1024**3)
    provider._ps = SimpleNamespace(virtual_memory=lambda: memory)
    monkeypatch.setitem(app.ctx.providers, "E01", provider)
    headers = {"Authorization": "Bearer " + app.a.api_key}
    with TestClient(create_app(app.ctx), headers=headers) as http:
        for ready in (True, False):
            engines = http.get("/api/v1/engines").json()["engines"]
            assert next(e for e in engines if e["id"] == "E01")["memory_ready"] is ready
            assert all("memory_ready" not in e for e in engines if e["id"] != "E01")
            memory.available -= 1
    page = SimpleNamespace(roi=None, layout="page", width_px=100, height_px=100)
    with pytest.raises(EngineError) as err:
        provider.recognize(page, 5)
    assert err.value.code == EngineErrorCode.RATE_LIMITED
