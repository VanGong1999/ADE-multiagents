"""Mac CPU page sharing must never increase the number of document workers."""

from types import SimpleNamespace
from unittest.mock import patch

import psutil
import pytest

from omniocr import app_context
from omniocr.config import Concurrency, load_profile
from omniocr.pipeline.runner import _wave_width

pytestmark = pytest.mark.unit


def test_mac_mobile_configuration_keeps_one_document_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app_context, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setenv("OMNIOCR_PADDLE_DIR", "unused")
    for key in ("OMNIOCR_MINERU4_DIR", "OMNIOCR_CUSTOM_ENGINES"):
        monkeypatch.delenv(key, raising=False)
    with patch("omniocr.engines.paddle_mobile.PaddleMobile.__init__", return_value=None):
        profile, _, _ = app_context.local_configuration("cpu")
    assert profile.concurrency.worker_count() == 1
    assert profile.concurrency.global_ == load_profile("cpu").concurrency.global_ == 2


def test_document_cap_is_independent_of_page_width() -> None:
    caps = Concurrency(global_=2, per_external_engine=1, cpu_pool=4, worker_limit=1)
    assert caps.global_ == 2
    assert caps.worker_count() == caps.tenant_running_cap() == caps.workspace_running_cap() == 1
    assert caps.model_copy(update={"worker_limit": 4}).worker_count() == 2


def test_mobile_pair_checks_headroom_per_page(monkeypatch: pytest.MonkeyPatch) -> None:
    profile = load_profile("cpu")
    profile = profile.model_copy(update={"engines": ["E04", *profile.engines]})
    pair = ["E09", "E04"]
    mem = SimpleNamespace(total=8 << 30, available=3 << 30)
    monkeypatch.setattr(psutil, "virtual_memory", lambda: mem)
    assert _wave_width(profile, pair, 8_000_000) == 2
    assert _wave_width(profile, pair, 8_000_001) == 1
    assert _wave_width(profile, [*pair, "FIXTURE"], 100) == 1
    assert _wave_width(profile, ["E04", "E01"], 100) == 1
    low = profile.concurrency.model_copy(update={"global_": 1})
    assert _wave_width(profile.model_copy(update={"concurrency": low}), pair, 100) == 1
    mem.total -= 1
    assert _wave_width(profile, pair, 100) == 1
    mem.total += 1
    mem.available -= 1
    assert _wave_width(profile, pair, 100) == 1

    def unavailable() -> None:
        raise OSError

    monkeypatch.setattr(psutil, "virtual_memory", unavailable)
    assert _wave_width(profile, pair, 100) == 1
