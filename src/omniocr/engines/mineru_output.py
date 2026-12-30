"""Safety boundary for MinerU's local shared-filesystem output_dir contract."""

import os
import stat
import sys
from pathlib import Path
from urllib.parse import urlsplit

from omniocr.config import Approval
from omniocr.engines.base import EngineError, EngineErrorCode


class UnsafeMinerUOutput(EngineError):
    def __init__(self) -> None:
        super().__init__(EngineErrorCode.DISABLED, "MINERU_OUTPUT_OWNERSHIP_UNVERIFIED")


def _listener_owners(port: int) -> list[int]:
    # Only a direct IPv4 loopback listener is supported. Reject proxies, wildcard
    # bindings and multiple listeners. A socket UID alone cannot identify a writer.
    address = "0100007F" if sys.byteorder == "little" else "7F000001"
    owners = []
    with Path("/proc/net/tcp").open(encoding="ascii") as table:
        for line in table:
            cols = line.split()
            if len(cols) < 8 or cols[3] != "0A":
                continue
            host, _, number = cols[1].partition(":")
            if number == f"{port:04X}" and host in (address, "00000000"):
                owners.append(int(cols[7]) if host == address else -1)
    return owners


def require_safe_output(permit: Approval, endpoint: str, folder: Path) -> None:
    """Require operator verification of the writer and independent local checks."""
    uid = os.geteuid()
    expected = getattr(permit, "mineru_direct_writer_uid", None)
    if uid == 0 or type(expected) is not int or expected != uid:
        raise UnsafeMinerUOutput()
    try:
        info = folder.lstat()
        port = urlsplit(endpoint).port
        if (
            not port
            or endpoint != f"http://127.0.0.1:{port}/file_parse"
            or not stat.S_ISDIR(info.st_mode)
            or info.st_uid != uid
            or stat.S_IMODE(info.st_mode) != 0o700
            or folder.absolute() != folder.resolve(strict=True)
            or _listener_owners(port) != [uid]
        ):
            raise UnsafeMinerUOutput()
    except (OSError, ValueError, RuntimeError) as exc:
        if isinstance(exc, UnsafeMinerUOutput):
            raise
        raise UnsafeMinerUOutput() from None
