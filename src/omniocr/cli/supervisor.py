"""Opt-in single-service supervision. Only the bound socket survives a generation."""

from __future__ import annotations

import argparse
import logging
import multiprocessing as mp
import os
import signal
import socket
import threading
from typing import Any

from omniocr.observability.logs import configure, event

_LOG = logging.getLogger("omniocr.supervisor")
_DELAYS = (1, 2, 4, 8, 16)
_STOP_TIMEOUT = 25


def _parent_guard() -> None:
    parent = mp.parent_process()
    if parent is not None:
        parent.join()
        # A supervisor lost to SIGKILL cannot forward its normal shutdown.
        os.kill(os.getpid(), signal.SIGTERM)


def _serve(args: argparse.Namespace, listener: socket.socket, announced: Any) -> None:
    from sqlalchemy.exc import DBAPIError
    from sqlalchemy.exc import TimeoutError as PoolTimeout

    from omniocr.api.errors import database_unavailable
    from omniocr.cli.main import cmd_serve
    from omniocr.storage.db import SchemaSkewError

    configure()
    threading.Thread(target=_parent_guard, daemon=True).start()
    try:
        status = cmd_serve(args, listener, announced)
    except (DBAPIError, PoolTimeout) as exc:
        status = 75 if database_unavailable(exc) else 2
        event(_LOG, "service_database_error", logging.ERROR, code=status)
    except (SchemaSkewError, ValueError, FileNotFoundError):
        event(_LOG, "service_configuration_error", logging.ERROR)
        status = 2
    except Exception:  # Never write exception text, environment variables or DSNs to stderr.
        event(_LOG, "service_crashed", logging.ERROR)
        status = 1
    raise SystemExit(status)


def supervise(args: argparse.Namespace) -> int:
    """Spawn a clean child for every attempt. No DB pool, OCR provider or authorization is inherited."""
    configure()
    ctx = mp.get_context("spawn")
    stopping = threading.Event()
    announced = ctx.RawValue("b", 0)

    def stop(signum: int, frame: Any) -> None:
        stopping.set()

    saved = {sig: signal.signal(sig, stop) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind((args.host, args.port))
            for attempt, delay in enumerate((0, *_DELAYS), 1):
                if stopping.wait(delay):
                    return 0
                child = ctx.Process(target=_serve, args=(args, listener, announced))
                child.start()
                try:
                    event(_LOG, "service_spawn", attempt=attempt, worker=child.pid)
                    while child.is_alive() and not stopping.is_set():
                        child.join(0.25)
                finally:
                    if child.is_alive():
                        child.terminate()
                        child.join(_STOP_TIMEOUT)
                    if child.is_alive():
                        child.kill()
                    child.join(5)
                    if child.is_alive():
                        raise RuntimeError("service did not stop")
                    code = child.exitcode
                    child.close()
                if stopping.is_set() or code == 0:
                    return 0
                if code == 2:
                    return 2
                event(_LOG, "service_lost", logging.WARNING, attempt=attempt, code=code)
            event(_LOG, "service_restarts_exhausted", logging.ERROR)
            return 1
    finally:
        for sig, handler in saved.items():
            signal.signal(sig, handler)
