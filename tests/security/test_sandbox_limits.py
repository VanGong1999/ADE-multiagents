from __future__ import annotations

import io
import sys

import pytest

from omniocr.intake.sandbox import SandboxError, SandboxLimits, run_worker
from omniocr.intake.validate import MediaRejected, safe_filename, validate_media
from omniocr.storage.artifacts import ArtifactTooLarge

pytestmark = pytest.mark.security

LAUNCHERS = pytest.mark.parametrize("launch", ["zygote", "exec"])


@LAUNCHERS
def test_memory_limit_kills_allocation(launch: str) -> None:
    with pytest.raises(SandboxError) as exc:
        run_worker(
            ["selftest-alloc", str(3 << 30)],
            SandboxLimits(address_space_bytes=512 << 20, wall_seconds=30, launch=launch),  # type: ignore[arg-type]
        )
    assert exc.value.code in {"SANDBOX_CRASHED", "SANDBOX_KILLED"}


@LAUNCHERS
def test_wall_clock_timeout(launch: str) -> None:
    with pytest.raises(SandboxError) as exc:
        run_worker(["selftest-spin"], SandboxLimits(wall_seconds=1.0, cpu_seconds=30, launch=launch))  # type: ignore[arg-type]
    assert exc.value.code == "SANDBOX_TIMEOUT"


@LAUNCHERS
def test_cpu_limit(launch: str) -> None:
    with pytest.raises(SandboxError) as exc:
        run_worker(["selftest-spin"], SandboxLimits(wall_seconds=20.0, cpu_seconds=1, launch=launch))  # type: ignore[arg-type]
    assert exc.value.code == "SANDBOX_KILLED"


@LAUNCHERS
@pytest.mark.parametrize(
    "cmd,event", [("selftest-socket", "socket.__new__"), ("selftest-exec", "subprocess.Popen")]
)
def test_worker_refuses_sockets_and_child_processes(cmd: str, event: str, launch: str) -> None:
    with pytest.raises(SandboxError) as exc:
        run_worker([cmd], SandboxLimits(launch=launch))  # type: ignore[arg-type]
    assert exc.value.code == "EFFECT_DENIED" and event in str(exc.value)


@LAUNCHERS
def test_unknown_command_rejected(launch: str) -> None:
    with pytest.raises(SandboxError) as exc:
        run_worker(["rm", "-rf", "/"], SandboxLimits(launch=launch))  # type: ignore[arg-type]
    assert exc.value.code == "BAD_INVOCATION"


def test_zygote_child_sees_only_the_minimal_environment_and_its_own_directory(tmp_path) -> None:  # type: ignore[no-untyped-def]
    out = run_worker(["selftest-env"], SandboxLimits(launch="zygote"))
    assert set(out["env"]) <= {
        "PATH",
        "PYTHONPATH",
        "OMP_NUM_THREADS",
        "OPENBLAS_NUM_THREADS",
        "OPENCV_FOR_THREADS_NUM",
        "MALLOC_ARENA_MAX",
        "LANG",
        "LD_LIBRARY_PATH",  # written by OpenCV's loader at import, pointing at its bundled libs
    }
    assert out["cwd"].split("/")[-1].startswith("omniocr-sbx-") and out["open_fds"] == [0, 1, 2]
    assert out["sid_is_self"]
    if sys.platform == "darwin":
        with pytest.raises(SandboxError, match="resident memory limit"):
            run_worker(["selftest-spin"], SandboxLimits(address_space_bytes=1, wall_seconds=3))
    else:
        assert out["rlimit_as"] == SandboxLimits().address_space_bytes


def test_each_zygote_job_runs_in_a_fresh_process() -> None:
    pids = {run_worker(["selftest-env"])["pid"] for _ in range(3)}
    assert len(pids) == 3


@pytest.mark.parametrize(
    "name,head,code",
    [
        ("a.pdf", b"\x89PNG\r\n\x1a\n....", "MEDIA_MISMATCH"),
        ("a.exe", b"MZ....", "UNSUPPORTED_MEDIA"),
        ("a.pdf", b"<html>", "UNSUPPORTED_MEDIA"),
        ("noext", b"%PDF-1.4", "UNSUPPORTED_MEDIA"),
    ],
)
def test_media_validation(name: str, head: bytes, code: str) -> None:
    with pytest.raises(MediaRejected) as exc:
        validate_media(name, head)
    assert exc.value.code == code


def test_filename_sanitized() -> None:
    assert safe_filename("../../etc/passwd") == "passwd"
    assert safe_filename("..\\..\\a<b>.pdf") == "ab.pdf"
    assert safe_filename("") == "upload"


def test_oversize_upload_rejected_and_staging_cleaned(app) -> None:
    store = app.ctx.store
    with pytest.raises(ArtifactTooLarge):
        store.stage_stream(io.BytesIO(b"x" * 4096), max_bytes=1024, chunk=512)
    assert list((store.root / ".staging").iterdir()) == []


def test_mismatched_upload_rejected_by_intake(app) -> None:
    with pytest.raises(MediaRejected):
        app.ctx.intake.submit(app.a.scope, "x.pdf", io.BytesIO(b"\x89PNG\r\n\x1a\nxxxx"), "k", {"fields": []})
    assert list((app.ctx.store.root / ".staging").iterdir()) == []


def test_zygote_that_cannot_start_falls_back_to_a_fresh_interpreter(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    import omniocr.intake.sandbox as sbx

    def broken() -> None:
        raise sbx._ZygoteLost("start refused")

    monkeypatch.setattr(sbx, "_shared_zygote", broken)
    out = run_worker(["selftest-env"])
    assert out["sid_is_self"] and out["cwd"].split("/")[-1].startswith("omniocr-sbx-")


@pytest.mark.skipif(sys.platform == "darwin", reason="Darwin uses fresh interpreters")
def test_dead_zygote_is_replaced_on_the_next_call() -> None:
    import omniocr.intake.sandbox as sbx

    first = run_worker(["selftest-env"])
    zyg = sbx._shared_zygote()
    zyg._proc.kill()
    zyg._proc.wait()
    second = run_worker(["selftest-env"])
    assert sbx._shared_zygote() is not zyg and second["pid"] != first["pid"]
