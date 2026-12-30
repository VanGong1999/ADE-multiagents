"""A threaded Mac workbench must never execute Python between fork and exec."""

import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest

from omniocr.intake.sandbox import SandboxError, SandboxLimits, run_worker

pytestmark = [pytest.mark.security, pytest.mark.skipif(sys.platform != "darwin", reason="macOS launcher")]


def test_limits_in_fresh_interpreter_before_parsing(monkeypatch: pytest.MonkeyPatch) -> None:
    popen = subprocess.Popen

    def launch(*args, **kwargs):
        assert kwargs.get("preexec_fn") is None
        return popen(*args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", launch)
    with ThreadPoolExecutor(max_workers=1) as pool:
        report = pool.submit(
            run_worker,
            ["selftest-env"],
            SandboxLimits(cpu_seconds=7, file_size_bytes=4096, open_files=32),
        ).result(timeout=15)
    assert report["sid_is_self"] and report["open_fds"] == [0, 1, 2]
    assert report["limits"] == {"cpu": [7, 7], "file": [4096, 4096], "fds": [32, 32], "core": [0, 0]}


def test_bad_limit_cannot_start_parser() -> None:
    with pytest.raises(SandboxError, match="SANDBOX_CRASHED"):
        run_worker(["selftest-env"], SandboxLimits(cpu_seconds=-1))
