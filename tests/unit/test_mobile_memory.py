"""Mac PP-OCRv5 process supervision without allocating large pages."""

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import psutil
import pytest

from omniocr.engines import paddle_mobile as mobile
from omniocr.engines.base import EngineError, EngineErrorCode, PageInput

PAGE = PageInput(Path("input.png"), 100, 50, 72, 0, "0" * 64, "eng")


@pytest.fixture
def worker(monkeypatch):
    monkeypatch.setattr(mobile, "sys", SimpleNamespace(platform="darwin", executable=sys.executable))
    monkeypatch.setattr(mobile, "verified", lambda *_: b"")
    monkeypatch.setattr(mobile.importlib.util, "find_spec", lambda *_: True)
    monkeypatch.setattr(psutil, "virtual_memory", lambda: SimpleNamespace(available=1 << 30))
    proc = Mock(pid=123, returncode=0)
    proc.poll.return_value = None
    proc.communicate.return_value = (b'{"rows":[]}', None)
    proc.__enter__ = Mock(return_value=proc)
    proc.__exit__ = Mock(return_value=False)
    start = Mock(return_value=proc)
    monkeypatch.setattr(subprocess, "Popen", start)
    monkeypatch.setattr(subprocess, "run", Mock(side_effect=AssertionError("unguarded worker")))
    child = Mock()
    child.memory_info.return_value = SimpleNamespace(rss=1536 << 20)
    monkeypatch.setattr(psutil, "Process", lambda pid: child)
    return mobile.PaddleMobile(Path(".")), start, proc, child


def test_low_headroom_blocks_before_start(worker, monkeypatch):
    engine, start, _, _ = worker
    monkeypatch.setattr(psutil, "virtual_memory", lambda: SimpleNamespace(available=(1 << 30) - 1))
    with pytest.raises(EngineError) as error:
        engine.recognize(PAGE, 2)
    assert error.value.code.value == "ENGINE_MEMORY_LIMIT" and not error.value.retryable
    start.assert_not_called()


def test_over_limit_stops_and_reaps(worker):
    engine, _, proc, child = worker
    child.memory_info.side_effect = [SimpleNamespace(rss=10), SimpleNamespace(rss=(1536 << 20) + 1)]
    proc.communicate.side_effect = subprocess.TimeoutExpired("worker", 0.05)
    with pytest.raises(EngineError) as error:
        engine.recognize(PAGE, 2)
    assert error.value.code.value == "ENGINE_MEMORY_LIMIT" and not error.value.retryable
    proc.kill.assert_called_once()
    proc.wait.assert_called_once()


def test_worker_at_limit_returns_original_bytes(worker):
    engine, _, proc, _ = worker
    proc.poll.return_value = 0
    assert engine.recognize(PAGE, 2).raw_payload == b'{"rows":[]}'
    proc.kill.assert_not_called()


def test_exited_before_monitor_preserves_success(worker, monkeypatch):
    engine, _, proc, _ = worker
    proc.poll.return_value = 0
    monkeypatch.setattr(psutil, "Process", Mock(side_effect=psutil.NoSuchProcess(123)))
    assert engine.recognize(PAGE, 2).observations == []
    proc.kill.assert_not_called()


def test_deadline_kills_without_waiting_for_the_page(worker, monkeypatch):
    engine, _, proc, _ = worker
    monkeypatch.setattr(mobile, "time", SimpleNamespace(monotonic=Mock(side_effect=[10, 15])))
    with pytest.raises(EngineError) as error:
        engine.recognize(PAGE, 2)
    assert error.value.code is EngineErrorCode.TIMEOUT
    proc.kill.assert_called_once()
    proc.wait.assert_called_once()


def test_worker_exit_discards_partial_output(worker):
    engine, _, proc, _ = worker
    proc.returncode = 1
    proc.poll.return_value = 1
    with pytest.raises(EngineError) as error:
        engine.recognize(PAGE, 2)
    assert error.value.code is EngineErrorCode.UNAVAILABLE


def test_real_child_is_stopped_with_a_tiny_test_limit(monkeypatch):
    monkeypatch.setattr(psutil, "virtual_memory", lambda: SimpleNamespace(available=1 << 30))
    monkeypatch.setattr(mobile, "_MAC_RSS_LIMIT", 1)
    with pytest.raises(EngineError) as error:
        mobile._mac_output([sys.executable, "-I", "-c", "import time;time.sleep(4)"], {}, 2)
    assert error.value.code is EngineErrorCode.MEMORY_LIMIT


def test_monitor_drains_real_pipe_across_intervals(monkeypatch):
    monkeypatch.setattr(psutil, "virtual_memory", lambda: SimpleNamespace(available=1 << 30))
    code = "import time,sys;sys.stdout.write('a'*200000);sys.stdout.flush();time.sleep(.12);print('end')"
    assert mobile._mac_output([sys.executable, "-I", "-c", code], {}, 5) == b"a" * 200000 + b"end\n"
