"""Run the parser in a child process with rlimits, a minimal environment and a wall-clock timeout.

Two launchers give the same isolation per document: ``zygote`` forks each job from a pre-loaded fork
server (:mod:`omniocr.intake.zygote`) so library imports are paid once; ``exec`` starts a fresh
interpreter per job. A zygote that cannot start or dies falls back to ``exec`` for that call.
"""

from __future__ import annotations

import atexit
import contextlib
import json
import os
import resource
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any, Literal

ZYGOTE_START_SECONDS = 60.0


@dataclass(frozen=True)
class SandboxLimits:
    address_space_bytes: int = 2 << 30
    cpu_seconds: int = 60
    file_size_bytes: int = 256 << 20
    open_files: int = 64
    wall_seconds: float = 90.0
    launch: Literal["zygote", "exec"] = "zygote"


class SandboxError(RuntimeError):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


def _env(cwd: str | None = None) -> dict[str, str]:
    return {
        "PATH": "/usr/bin:/bin",
        **({"TMPDIR": cwd} if cwd and os.environ.get("OMNIOCR_PRIVATE_TMP") == "1" else {}),
        "PYTHONPATH": os.pathsep.join(p for p in sys.path if p),
        "OMP_NUM_THREADS": "1",
        "OPENBLAS_NUM_THREADS": "1",
        "OPENCV_FOR_THREADS_NUM": "1",
        "MALLOC_ARENA_MAX": "2",
        "LANG": "C.UTF-8",
    }


def _limiter(limits: SandboxLimits):  # type: ignore[no-untyped-def]
    def apply() -> None:
        if sys.platform != "darwin":
            resource.setrlimit(resource.RLIMIT_AS, (limits.address_space_bytes, limits.address_space_bytes))
        resource.setrlimit(resource.RLIMIT_CPU, (limits.cpu_seconds, limits.cpu_seconds))
        resource.setrlimit(resource.RLIMIT_FSIZE, (limits.file_size_bytes, limits.file_size_bytes))
        resource.setrlimit(resource.RLIMIT_NOFILE, (limits.open_files, limits.open_files))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        os.setsid()

    return apply


def _exception_class(stderr: bytes) -> str:
    """Only the exception class name of a crash; messages may quote untrusted document content."""
    lines = [ln for ln in stderr.decode("utf-8", "replace").splitlines() if ln.strip()]
    if not lines:
        return ""
    head = lines[-1].split(":", 1)[0].strip()
    return head if head.replace(".", "").replace("_", "").isalnum() and len(head) <= 80 else ""


def _result(returncode: int, stdout: bytes, stderr: bytes) -> dict[str, Any]:
    if returncode not in (0, 3):
        reason = "SANDBOX_KILLED" if returncode < 0 else "SANDBOX_CRASHED"
        raise SandboxError(reason, f"exit {returncode} {_exception_class(stderr)}".rstrip())
    try:
        out: dict[str, Any] = json.loads(stdout.decode("utf-8") or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SandboxError("SANDBOX_BAD_OUTPUT") from exc
    if not out.get("ok"):
        raise SandboxError(str(out.get("code", "SANDBOX_ERROR")), str(out.get("detail", "")))
    return out


class _ZygoteLost(RuntimeError):
    pass


class _Zygote:
    """One fork server per coordinator process; requests may come from any thread."""

    def __init__(self) -> None:
        self.owner = os.getpid()
        self._home = tempfile.TemporaryDirectory(prefix="omniocr-zyg-")
        self._proc = subprocess.Popen(
            [sys.executable, "-I", "-m", "omniocr.intake.zygote"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=_env(self._home.name),
            cwd=self._home.name,
            start_new_session=True,
        )
        assert self._proc.stdin is not None and self._proc.stdout is not None
        self._stdin: IO[bytes] = self._proc.stdin
        self._lock = threading.Lock()
        self._next = 0
        self._waiting: dict[int, tuple[threading.Event, list[dict[str, Any]]]] = {}
        self._alive = True
        ready = threading.Event()
        self._reader = threading.Thread(
            target=self._read, args=(self._proc.stdout, ready), name="omniocr-zygote", daemon=True
        )
        self._reader.start()
        if not ready.wait(ZYGOTE_START_SECONDS) or not self._alive:
            self.close()
            raise _ZygoteLost("zygote did not start")

    def _read(self, stream: IO[bytes], ready: threading.Event) -> None:
        for line in stream:
            try:
                msg = json.loads(line)
            except ValueError:
                break
            if msg.get("ready"):
                ready.set()
                continue
            with self._lock:
                slot = self._waiting.pop(msg.get("id"), None)
            if slot is not None:
                slot[1].append(msg)
                slot[0].set()
        with self._lock:
            self._alive = False
            pending = list(self._waiting.values())
            self._waiting.clear()
        ready.set()
        for event, _ in pending:
            event.set()

    @property
    def alive(self) -> bool:
        return self._alive and self._proc.poll() is None

    def run(self, args: list[str], limits: SandboxLimits, cwd: str) -> tuple[int, bool]:
        """(returncode, timed_out); a signal is reported as a negative return code."""
        event: threading.Event = threading.Event()
        box: list[dict[str, Any]] = []
        req = {
            "args": args,
            "cwd": cwd,
            "limits": {
                "as": limits.address_space_bytes,
                "cpu": limits.cpu_seconds,
                "fsize": limits.file_size_bytes,
                "nofile": limits.open_files,
                "wall": limits.wall_seconds,
            },
        }
        with self._lock:
            if not self._alive:
                raise _ZygoteLost("zygote exited")
            self._next += 1
            rid = self._next
            self._waiting[rid] = (event, box)
            try:
                self._stdin.write((json.dumps({"id": rid, **req}) + "\n").encode())
                self._stdin.flush()
            except (BrokenPipeError, OSError) as exc:
                self._waiting.pop(rid, None)
                raise _ZygoteLost("zygote pipe closed") from exc
        if not event.wait(limits.wall_seconds + 30.0) or not box:
            with self._lock:
                self._waiting.pop(rid, None)
            self.close()
            raise _ZygoteLost("no reply from zygote")
        msg = box[0]
        if msg["status"] == "timeout":
            return 0, True
        if msg["status"] == "signal":
            return -int(msg["code"]), False
        if msg["status"] == "exit":
            return int(msg["code"]), False
        raise _ZygoteLost(f"zygote refused: {msg['status']}")

    def close(self) -> None:
        self._alive = False
        with contextlib.suppress(OSError):
            self._stdin.close()
        try:
            self._proc.wait(5)
        except subprocess.TimeoutExpired:
            self._proc.kill()
            self._proc.wait()
        self._home.cleanup()


_zygote: _Zygote | None = None
_zygote_lock = threading.Lock()


def _shared_zygote() -> _Zygote:
    global _zygote
    with _zygote_lock:
        if _zygote is None or _zygote.owner != os.getpid() or not _zygote.alive:
            if _zygote is not None and _zygote.owner == os.getpid():
                _zygote.close()
            _zygote = _Zygote()
        return _zygote


@atexit.register
def _shutdown() -> None:
    if _zygote is not None and _zygote.owner == os.getpid():
        _zygote.close()


def _run_mac(args: list[str], limits: SandboxLimits, cwd: str) -> tuple[int, bytes, bytes]:
    """Darwin lacks procfs and rejects RLIMIT_AS. Monitor the child from outside."""
    import psutil

    deadline = time.monotonic() + limits.wall_seconds
    with subprocess.Popen(
        [
            sys.executable,
            "-I",
            "-m",
            "omniocr.intake.sandbox_worker",
            "--mac-limits",
            str(limits.cpu_seconds),
            str(limits.file_size_bytes),
            str(limits.open_files),
            *args,
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=_env(cwd),
        cwd=cwd,
        # The workbench may already have OCR threads. No Python callback between fork and exec.
        start_new_session=True,
    ) as proc:
        try:
            child = psutil.Process(proc.pid)
            while (remaining := deadline - time.monotonic()) > 0:
                try:
                    out, err = proc.communicate(timeout=min(remaining, 0.025))
                    return proc.returncode, out, err
                except subprocess.TimeoutExpired:
                    with contextlib.suppress(psutil.NoSuchProcess):
                        if child.memory_info().rss > limits.address_space_bytes:
                            raise SandboxError("SANDBOX_KILLED", "resident memory limit") from None
            raise SandboxError("SANDBOX_TIMEOUT", f"{limits.wall_seconds}s")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()


def _run_exec(args: list[str], limits: SandboxLimits, cwd: str) -> tuple[int, bytes, bytes]:
    try:
        proc = subprocess.run(
            [sys.executable, "-I", "-m", "omniocr.intake.sandbox_worker", *args],
            capture_output=True,
            timeout=limits.wall_seconds,
            env=_env(cwd),
            cwd=cwd,
            preexec_fn=_limiter(limits),
            check=False,
        )  # noqa: PLW1509
    except subprocess.TimeoutExpired as exc:
        raise SandboxError("SANDBOX_TIMEOUT", f"{limits.wall_seconds}s") from exc
    return proc.returncode, proc.stdout, proc.stderr


def run_worker(args: list[str], limits: SandboxLimits | None = None) -> dict[str, Any]:
    limits = limits or SandboxLimits()
    with tempfile.TemporaryDirectory(prefix="omniocr-sbx-") as cwd:
        if sys.platform == "darwin":
            rc, out, err = _run_mac(args, limits, cwd)
        elif limits.launch == "zygote":
            try:
                rc, timed_out = _shared_zygote().run(args, limits, cwd)
            except _ZygoteLost:
                rc, out, err = _run_exec(args, limits, cwd)
            else:
                if timed_out:
                    raise SandboxError("SANDBOX_TIMEOUT", f"{limits.wall_seconds}s")
                d = Path(cwd)
                out = (d / "stdout").read_bytes() if (d / "stdout").exists() else b""
                err = (d / "stderr").read_bytes() if (d / "stderr").exists() else b""
        else:
            rc, out, err = _run_exec(args, limits, cwd)
    return _result(rc, out, err)
