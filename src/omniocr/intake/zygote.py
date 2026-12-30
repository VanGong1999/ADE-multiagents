"""Pre-loaded fork server for the parse sandbox (ADR-0007 addendum 2).

Started by the coordinator with the same minimal environment, ``-I`` and session isolation as an exec'd
worker. It only imports the parser libraries and warms pdfium on two constant pages defined below; it
never opens a submitted document. Each request forks one fresh
child that applies the rlimits, moves into the request's private directory, redirects its standard
streams to files there and then runs :func:`omniocr.intake.sandbox_worker.main`, which installs the
audit hook before touching the input. A child never outlives its request and never serves a second one.

Protocol (newline-delimited JSON on stdin/stdout, coordinator only):
  -> {"id": int, "args": [str], "cwd": str, "limits": {"as": int, "cpu": int, "fsize": int,
      "nofile": int, "wall": float}}
  <- {"ready": true} once after start, then {"id": int, "status": "exit"|"signal"|"timeout"|"busy",
      "code": int}
"""

from __future__ import annotations

import contextlib
import json
import os
import resource
import selectors
import signal
import sys
import time
import traceback
from typing import Any

MAX_CHILDREN = 64
MAX_REQUEST_BYTES = 64 << 10
PRELOAD = (
    "numpy",
    "cv2",
    "pypdfium2",
    "pypdfium2.raw",
    "PIL.Image",
    "omniocr.cv.base",
    "omniocr.cv.decode",
    "omniocr.cv.structure",
    "omniocr.cv.number_orientation",
    "omniocr.intake.pdf_classify",
    "omniocr.layout.ruled_tables",
    "omniocr.intake.sandbox_worker",
)


WARM_FONTS = (
    b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    b"<< /Type /Font /Subtype /Type0 /BaseFont /STSong-Light /Encoding /UniGB-UCS2-H /DescendantFonts "
    b"[<< /Type /Font /Subtype /CIDFontType0 /BaseFont /STSong-Light /CIDSystemInfo "
    b"<< /Registry (Adobe) /Ordering (GB1) /Supplement 2 >> >>] >>",
)


def _warm_pdf(font: bytes) -> bytes:
    """A one-glyph page built from constants here; loading it runs pdfium's one-time font-mapper setup
    (~40 ms) in the zygote instead of in every child."""
    stream = b"BT /F1 12 Tf 10 50 Td (A) Tj ET"
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 100 100] /Resources << /Font << /F1 4 0 R >> >> "
        b"/Contents 5 0 R >>",
        font,
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
    ]
    out, offsets = b"%PDF-1.4\n", []
    for i, obj in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + obj + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    return out + b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)


def _preload() -> None:
    import importlib

    for name in PRELOAD:
        importlib.import_module(name)
    import cv2
    import pypdfium2 as pdfium

    cv2.setNumThreads(1)  # no worker threads may exist when forking
    for font in WARM_FONTS:
        doc = pdfium.PdfDocument(_warm_pdf(font))
        try:
            doc[0].close()
        finally:
            doc.close()


def _child(req: dict[str, Any]) -> int:
    from omniocr.intake import sandbox_worker

    os.setsid()
    signal.set_wakeup_fd(-1)
    signal.signal(signal.SIGCHLD, signal.SIG_DFL)
    os.chdir(req["cwd"])
    if "TMPDIR" in os.environ:  # Only the private local launcher passes this into the sandbox.
        import tempfile

        os.environ["TMPDIR"] = req["cwd"]
        tempfile.tempdir = req["cwd"]
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    out = os.open("stdout", flags, 0o600)
    err = os.open("stderr", flags, 0o600)
    null = os.open(os.devnull, os.O_RDONLY)
    os.dup2(null, 0)
    os.dup2(out, 1)
    os.dup2(err, 2)
    for fd in [int(f) for f in os.listdir("/proc/self/fd")]:
        if fd > 2:
            with contextlib.suppress(OSError):
                os.close(fd)
    sys.stdin = open(0, encoding="utf-8", closefd=False)  # noqa: SIM115
    sys.stdout = open(1, "w", encoding="utf-8", closefd=False)  # noqa: SIM115
    sys.stderr = open(2, "w", encoding="utf-8", closefd=False)  # noqa: SIM115
    lim = req["limits"]
    resource.setrlimit(resource.RLIMIT_AS, (lim["as"], lim["as"]))
    resource.setrlimit(resource.RLIMIT_CPU, (lim["cpu"], lim["cpu"]))
    resource.setrlimit(resource.RLIMIT_FSIZE, (lim["fsize"], lim["fsize"]))
    resource.setrlimit(resource.RLIMIT_NOFILE, (lim["nofile"], lim["nofile"]))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    try:
        rc = sandbox_worker.main([str(a) for a in req["args"]])
    except SystemExit as exc:
        rc = exc.code if isinstance(exc.code, int) else 1
    except BaseException:  # noqa: BLE001 - reported to the coordinator as a crash, class name only
        traceback.print_exc()
        rc = 1
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except Exception:  # noqa: BLE001
        rc = rc or 1
    return int(rc)


def _valid(req: Any) -> bool:
    if not isinstance(req, dict) or not isinstance(req.get("id"), int):
        return False
    lim = req.get("limits")
    return (
        isinstance(req.get("args"), list)
        and all(isinstance(a, str) for a in req["args"])
        and isinstance(req.get("cwd"), str)
        and os.path.isdir(req["cwd"])
        and isinstance(lim, dict)
        and all(isinstance(lim.get(k), int) and lim[k] > 0 for k in ("as", "cpu", "fsize", "nofile"))
        and isinstance(lim.get("wall"), (int, float))
        and lim["wall"] > 0
    )


def serve() -> int:
    _preload()
    wake_r, wake_w = os.pipe()
    os.set_blocking(wake_r, False)
    os.set_blocking(wake_w, False)
    signal.signal(signal.SIGCHLD, lambda *_: None)
    signal.set_wakeup_fd(wake_w)
    sel = selectors.DefaultSelector()
    sel.register(0, selectors.EVENT_READ)
    sel.register(wake_r, selectors.EVENT_READ)
    children: dict[int, tuple[int, float]] = {}  # pid -> (request id, deadline)
    buf = b""

    def reply(obj: dict[str, Any]) -> None:
        with contextlib.suppress(BrokenPipeError):
            os.write(1, (json.dumps(obj) + "\n").encode())

    def kill(pid: int) -> None:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(pid, signal.SIGKILL)  # the child's own session, once setsid() has run
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)

    reply({"ready": True})
    open_input = True
    while open_input or children:
        now = time.monotonic()
        timeout = min((d for _, d in children.values()), default=now + 1.0) - now
        for key, _ in sel.select(max(0.0, min(timeout, 1.0))):
            if key.fd == wake_r:
                try:
                    while os.read(wake_r, 512):
                        pass
                except BlockingIOError:
                    pass
                continue
            chunk = os.read(0, 65536)
            if not chunk:
                open_input = False
                sel.unregister(0)
                for pid in children:
                    kill(pid)
                continue
            buf += chunk
            if len(buf) > MAX_REQUEST_BYTES and b"\n" not in buf:
                return 2
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                try:
                    req = json.loads(line)
                except ValueError:
                    return 2
                if not _valid(req):
                    return 2
                if len(children) >= MAX_CHILDREN:
                    reply({"id": req["id"], "status": "busy", "code": 0})
                    continue
                pid = os.fork()
                if pid == 0:
                    code = 1
                    try:
                        code = _child(req)
                    finally:
                        os._exit(code)
                children[pid] = (req["id"], time.monotonic() + float(req["limits"]["wall"]))
        while children:
            try:
                pid, status = os.waitpid(-1, os.WNOHANG)
            except ChildProcessError:
                break
            if pid == 0:
                break
            rid, _ = children.pop(pid)
            if os.WIFSIGNALED(status):
                reply({"id": rid, "status": "signal", "code": os.WTERMSIG(status)})
            else:
                reply({"id": rid, "status": "exit", "code": os.WEXITSTATUS(status)})
        now = time.monotonic()
        for pid, (rid, deadline) in list(children.items()):
            if now >= deadline:
                kill(pid)
                os.waitpid(pid, 0)
                children.pop(pid)
                reply({"id": rid, "status": "timeout", "code": 0})
    return 0


if __name__ == "__main__":
    sys.exit(serve())
