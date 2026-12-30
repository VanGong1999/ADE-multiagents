"""Explicit, resumable installation of pinned CPU assets. Inference never fetches weights."""

from __future__ import annotations

import argparse
import errno
import fcntl
import hashlib
import os
import stat
import sys
from pathlib import Path
from typing import BinaryIO

import httpx

from omniocr.engines.paddle_mobile import FILES

REVISIONS = {
    "det": "e6f4fa85f00e168c862bc462aebca69eef9b3d3d",
    "rec": "ed152b8b495f84de93cda5709d768548a9127622",
}
SIZES = {"det.onnx": 4826518, "det.yml": 903, "rec.onnx": 16534782, "rec.yml": 148345}


def _fetch(client: httpx.Client, url: str, stream: BinaryIO, size: int, name: str) -> None:
    offset = stream.seek(0, os.SEEK_END)
    headers = {"Accept-Encoding": "identity"}
    if offset:
        headers["Range"] = f"bytes={offset}-"
    with client.stream("GET", url, headers=headers) as response:
        response.raise_for_status()
        if response.headers.get("Content-Encoding", "identity").lower() != "identity":
            raise ValueError(f"Unexpected encoding: {name}")
        if response.status_code == 206 and offset:
            if response.headers.get("Content-Range") != f"bytes {offset}-{size - 1}/{size}":
                raise ValueError(f"Invalid range: {name}")
        elif response.status_code == 200:
            # Some CDNs ignore Range and return the entire object.
            offset = 0
        else:
            raise ValueError(f"Unexpected response: {name}")
        length = response.headers.get("Content-Length")
        if length is not None and length != str(size - offset):
            raise ValueError(f"Invalid length: {name}")
        stream.seek(offset)
        stream.truncate()

        def progress(done: int) -> None:
            print(f"{name} · {100 * done // size}% · {done:,}/{size:,} bytes", file=sys.stderr, flush=True)

        progress(offset)
        interval = max(65536, size // 20)
        report = offset + interval
        for chunk in response.iter_bytes(65536):
            if stream.tell() + len(chunk) > size:
                raise ValueError(f"Oversize download: {name}")
            stream.write(chunk)
            if stream.tell() >= report or stream.tell() == size:
                progress(stream.tell())
                report += interval
        if stream.tell() != size:
            raise httpx.ReadError(f"Incomplete download: {name}")
        stream.flush()
        os.fsync(stream.fileno())


def _publish(part: Path, target: Path) -> None:
    try:
        os.link(part, target)
    except OSError as exc:
        if exc.errno not in (errno.EPERM, errno.ENOTSUP, errno.ENOSYS):
            raise
        # FAT-family removable storage lacks hard links. Keep the installer lock
        # through the same-directory rename and never replace an existing model.
        if os.path.lexists(target):
            raise FileExistsError(target) from exc
        part.rename(target)
    else:
        part.unlink()


def _asset(target: Path, client: httpx.Client | None, url: str, size: int, digest: str) -> None:
    name = target.name
    if os.path.lexists(target) or client is None:
        if not target.is_file() or target.stat().st_size != size:
            raise ValueError(
                f"Missing or invalid model: {name}. Move any damaged file aside before reinstalling"
            )
        with target.open("rb") as source:
            if hashlib.file_digest(source, "sha256").hexdigest() != digest:
                raise ValueError(f"Invalid model: {name}. Move the damaged file aside before reinstalling")
        if client is not None:
            print(f"Verified locally · {name}", file=sys.stderr)
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(f".{name}.{digest[:16]}.part")
    fd = os.open(part, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(fd, "r+b") as stream:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not os.path.samestat(info, part.lstat()):
            raise ValueError(f"Unsafe partial file: {name}")
        if os.path.lexists(target):
            raise FileExistsError(target)
        try:
            if info.st_size > size:
                raise ValueError(f"Oversize partial: {name}")
            if info.st_size < size:
                _fetch(client, url, stream, size, name)
            stream.seek(0)
            if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                raise ValueError(f"Invalid checksum: {name}")
        except ValueError:
            # Keep a previous prefix when the server rejected a range before writing.
            if not info.st_size or stream.tell() != info.st_size or info.st_size >= size:
                part.unlink()
            raise
        _publish(part, target)
        print(f"Verified · {name}", file=sys.stderr)


def install(root: Path, client: httpx.Client | None) -> None:
    for name, digest in FILES.items():
        kind, ext = name.split(".")
        url = f"https://huggingface.co/PaddlePaddle/PP-OCRv5_mobile_{kind}_onnx/resolve/{REVISIONS[kind]}/inference.{ext}"
        _asset(root / name, client, url, SIZES[name], digest)


def install_mineru(root: Path, client: httpx.Client | None) -> None:
    from omniocr.engines.mineru4_weights import FILES as assets
    from omniocr.engines.mineru4_weights import REPOSITORY, REVISION

    for name, (size, digest) in assets.items():
        url = f"https://huggingface.co/opendatalab/{REPOSITORY}/resolve/{REVISION}/{name}"
        _asset(root / REPOSITORY / name, client, url, size, digest)


def main() -> int:
    parser = argparse.ArgumentParser(description="Install or verify pinned local OCR models")
    parser.add_argument("directory", type=Path)
    parser.add_argument("--mineru4", action="store_true", help="use MinerU 4 Basic ONNX assets instead")
    parser.add_argument("--check", action="store_true", help="verify only, without network or writes")
    args = parser.parse_args()
    action = install_mineru if args.mineru4 else install
    try:
        if args.check:
            action(args.directory, None)
        else:
            with httpx.Client(follow_redirects=True, timeout=60) as client:
                action(args.directory, client)
    except ValueError as exc:
        parser.error(f"{exc}. Check the model directory and retry.")
    except BlockingIOError:
        parser.error("Model file busy. Wait for the other installation to finish.")
    except (OSError, httpx.HTTPError) as exc:
        parser.error(
            f"Model installation failed ({type(exc).__name__}). Check network and disk, then rerun to resume."
        )
    print("Verified MinerU 4 Basic · 13 files" if args.mineru4 else "Verified PP-OCRv5 Mobile · 4 files")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
