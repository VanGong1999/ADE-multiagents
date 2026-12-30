"""Opt-in local Office import. Only the private PDF derivative supplies page coordinates."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from collections.abc import Callable
from pathlib import Path

from omniocr.intake.sandbox import SandboxError, SandboxLimits, run_worker

_PREFIX = "application/vnd.openxmlformats-officedocument."
OFFICE = {
    ".docx": _PREFIX + "wordprocessingml.document",
    ".xlsx": _PREFIX + "spreadsheetml.sheet",
    ".pptx": _PREFIX + "presentationml.presentation",
}
_MAIN = {".docx": "word/document.xml", ".xlsx": "xl/workbook.xml", ".pptx": "ppt/presentation.xml"}
_SLOT = threading.Lock()
_SEATBELT = """
(version 1)
(deny default)
(allow sysctl-read file-read-metadata file-map-executable mach-lookup ipc-posix* process-info*)
(allow signal (target self))
(allow process-exec (literal (param "BIN")))
(allow file-read-data (subpath "/System/Library") (subpath "/usr")
    (subpath "/Library/Fonts") (subpath "/private/etc") (literal "/dev/random") (literal "/dev/urandom")
    (subpath (param "APP")))
(allow file-read-data file-write* (subpath (param "WORK")) (literal "/dev/null"))
(allow file-read-data (literal "/") (subpath "/private/preboot") (subpath "/System/Volumes/Preboot")
    (subpath "/private/var/db/dyld") (subpath "/private/var/db/timezone"))
"""


def executable() -> Path | None:
    configured = os.environ.get("OMNIOCR_SOFFICE")
    if sys.platform != "darwin" or not configured or not Path("/usr/bin/sandbox-exec").is_file():
        return None
    path = Path(configured)
    if not path.is_absolute() or not path.is_file() or not os.access(path, os.X_OK):
        return None
    path = path.resolve()
    if path.parts[-3:] != ("Contents", "MacOS", "soffice") or path.parents[2].suffix != ".app":
        return None
    return path


def check_package(path: Path, extension: str) -> None:
    """Run only inside the existing limited parsing worker. Do not extract ZIP paths."""
    from xml.parsers.expat import ParserCreate

    def validate_xml(data: bytes, part: str) -> bool:
        # Only inspect package metadata. Never resolve DTDs or external entities.
        found = False

        def reject(*args: object) -> None:
            raise ValueError

        def start(name: str, attrs: dict[str, str]) -> None:
            nonlocal found
            if attrs.get("TargetMode", "").lower() == "external" and not attrs.get("Type", "").endswith(
                "/hyperlink"
            ):
                raise ValueError
            if (
                name == "Override"
                and attrs.get("PartName") == "/" + part
                and attrs.get("ContentType") == OFFICE[extension] + ".main+xml"
            ):
                found = True

        parser = ParserCreate()  # noqa: S318 - DTD declarations rejected before expansion.
        parser.StartDoctypeDeclHandler = reject
        parser.StartElementHandler = start
        parser.Parse(data, True)
        return found

    with zipfile.ZipFile(path) as package:
        entries = package.infolist()
        if len(entries) > 4096 or sum(e.file_size for e in entries) > 96 << 20:
            raise ValueError
        names = set()
        for entry in entries:
            key = entry.filename.casefold()
            if (
                entry.flag_bits & 1
                or entry.file_size > 32 << 20
                or key in names
                or key.startswith("/")
                or "\\" in key
                or ".." in key.split("/")
                or entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                or any(
                    x in key
                    for x in ("vbaproject", "activex/", "embeddings/", "externallinks/", "macrosheets/")
                )
            ):
                raise ValueError
            names.add(key)
        part = _MAIN[extension]
        if part not in package.namelist() or "_rels/.rels" not in names:
            raise ValueError
        for entry in entries:
            if not entry.filename.lower().endswith((".xml", ".rels")):
                continue
            data = package.read(entry)
            if b"<!DOCTYPE" in data or b"\x00" in data:
                raise ValueError
            if entry.filename.lower().endswith(".rels"):
                validate_xml(data, part)
        if not validate_xml(package.read("[Content_Types].xml"), part):
            raise ValueError


def convert(
    source: Path, media: str, limits: SandboxLimits, max_bytes: int, cancelled: Callable[[], bool]
) -> bytes:
    if cancelled():
        raise SandboxError("OFFICE_CANCELLED")
    binary = executable()
    if binary is None:
        raise SandboxError("OFFICE_UNAVAILABLE")
    extension = next(k for k, v in OFFICE.items() if v == media)
    run_worker(["office_check", str(source), extension], limits)
    deadline = time.monotonic() + min(60, limits.wall_seconds)
    while not _SLOT.acquire(timeout=0.25):
        if cancelled():
            raise SandboxError("OFFICE_CANCELLED")
        if time.monotonic() >= deadline:
            raise SandboxError("OFFICE_TIMEOUT")
    try:
        if cancelled():
            raise SandboxError("OFFICE_CANCELLED")
        if time.monotonic() >= deadline:
            raise SandboxError("OFFICE_TIMEOUT")
        with tempfile.TemporaryDirectory(prefix="omniocr-office-") as tmp:
            root = Path(tmp).resolve()
            # Use a copy: never grant the converter access to the uploaded original.
            shutil.copyfile(source, root / ("input" + extension))
            # Headless distributions may have no fontconfig search path. Without
            # a CJK fallback Writer can silently drop labels while retaining digits.
            fonts = root / "fonts.conf"
            fonts.write_text(
                '<?xml version="1.0"?><fontconfig><dir>/System/Library/Fonts</dir><dir>/Library/Fonts</dir>'
                '<cachedir prefix="xdg">fontconfig</cachedir><match target="pattern">'
                '<edit name="family" mode="append" binding="strong"><string>Heiti SC</string>'
                "</edit></match></fontconfig>",
                encoding="utf-8",
            )

            out = root / "input.pdf"
            cmd = [
                "/usr/bin/sandbox-exec",
                "-D",
                f"APP={binary.parents[2]}",
                "-D",
                f"BIN={binary}",
                "-D",
                f"WORK={root}",
                "-p",
                _SEATBELT,
                str(binary),
                "-env:UserInstallation=" + (root / "profile").as_uri(),
                "--headless",
                "--norestore",
                "--convert-to",
                "pdf",
                "--outdir",
                ".",
                "input" + extension,
            ]
            if cancelled():
                raise SandboxError("OFFICE_CANCELLED")
            with subprocess.Popen(
                cmd,
                cwd=root,
                env={
                    "FONTCONFIG_FILE": str(fonts),
                    "HOME": str(root),
                    "TMPDIR": str(root),
                    "LANG": "en_US.UTF-8",
                    "PATH": "/usr/bin:/bin",
                },
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            ) as proc:
                import psutil

                try:
                    monitor = psutil.Process(proc.pid)
                    poll_at = 0.0
                    while proc.poll() is None:
                        if time.monotonic() >= deadline:
                            raise SandboxError("OFFICE_TIMEOUT")
                        if time.monotonic() >= poll_at:
                            if cancelled():
                                raise SandboxError("OFFICE_CANCELLED")
                            poll_at = time.monotonic() + 0.5
                        if monitor.memory_info().rss > min(1 << 30, limits.address_space_bytes):
                            raise SandboxError("OFFICE_MEMORY_LIMIT")
                        if out.exists() and out.lstat().st_size > max_bytes:
                            raise SandboxError("OFFICE_OUTPUT_LIMIT")
                        time.sleep(0.08)
                except psutil.NoSuchProcess:
                    proc.wait(timeout=1)
                finally:
                    if proc.poll() is None:
                        proc.kill()
                if proc.wait() or out.is_symlink() or not out.is_file():
                    raise SandboxError("OFFICE_CONVERSION_FAILED")
            if out.stat().st_size > max_bytes:
                raise SandboxError("OFFICE_OUTPUT_LIMIT")
            data = out.read_bytes()
            if not data.startswith(b"%PDF-"):
                raise SandboxError("OFFICE_CONVERSION_FAILED")
            return data
    finally:
        _SLOT.release()
