"""Supplement a Linux or macOS pytest coverage run with isolated parser observations.

Run from the repository root on the same checkout immediately after the parent
suite. This reports code executed by worker processes, never extra test passes.
The original coverage database and test exit code remain separate.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest.mock import patch

import coverage
import pytest

from omniocr.intake import sandbox

WORKER = "omniocr.intake.sandbox_worker"
SUITE = [
    "tests/integration/test_fr02_inputs.py",
    "tests/integration/test_unicode_layer.py",
    "tests/integration/test_auto_orientation.py",
    "tests/integration/test_page_turns.py",
    "tests/integration/test_deskew.py",
    "tests/integration/test_scan_recovery.py",
    "tests/integration/test_table_grid_pipeline.py",
    "tests/integration/test_cny_comparison.py",
    "tests/integration/test_repair.py",
    "tests/integration/test_schema_registry.py::test_drafts_from_examples_and_acroform",
]


class _MeasuredProcess:
    """Only instrument the test sandbox's worker. Keep its interpreter isolation and limits."""

    def __init__(self, folder: Path):
        self.folder = folder

    def __getattr__(self, key: str) -> Any:
        return getattr(subprocess, key)

    def _instrument(self, argv: list[str]) -> list[str]:
        if argv[:4] == [sys.executable, "-I", "-m", WORKER]:
            argv = [
                *argv[:2],
                "-m",
                "coverage",
                "run",
                "--parallel-mode",
                "--include=*/omniocr/intake/sandbox_worker.py,*/omniocr/intake/pdf_text.py",
                "--data-file=" + str(self.folder / ".coverage"),
                *argv[2:],
            ]
        return argv

    def Popen(self, argv: list[str], *args: Any, **kwargs: Any) -> subprocess.Popen[bytes]:
        return subprocess.Popen(self._instrument(argv), *args, **kwargs)

    def run(self, argv: list[str], *args: Any, **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(self._instrument(argv), *args, **kwargs)


def merge(parent_path: Path, folder: Path, dest: Path) -> dict[str, int]:
    parent = coverage.CoverageData(basename=str(parent_path))
    parent.read()
    worker = str(Path(sandbox.__file__).with_name("sandbox_worker.py").resolve())
    allowed = {worker, str(Path(worker).with_name("pdf_text.py"))}
    if not allowed <= set(parent.measured_files()) or parent.has_arcs():
        raise ValueError("Use line coverage from the same checkout")
    output = dest / ".coverage"
    if output.exists() or (dest / "coverage.json").exists():
        raise FileExistsError("Use a fresh report directory")
    combined = coverage.CoverageData(basename=str(output))
    combined.update(parent)
    count = 0
    for path in folder.glob(".coverage.*"):
        child = coverage.CoverageData(basename=str(path))
        child.read()
        if not set(child.measured_files()) <= allowed or not child.lines(worker):
            raise ValueError("Expected observations for the parser only")
        combined.update(child)
        count += 1
    if not count:
        raise ValueError("No child observations")
    combined.write()
    report = coverage.Coverage(data_file=str(output), config_file=False)
    report.load()
    report.json_report(outfile=str(dest / "coverage.json"))
    return {"worker_processes": count, "measured_files": len(combined.measured_files())}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("parent", type=Path, help="Raw coverage database produced by the parent suite")
    parser.add_argument("output", type=Path, help="New directory for supplemental data")
    args = parser.parse_args()
    if sys.platform not in {"linux", "darwin"}:
        parser.error("Parser coverage requires a Linux or macOS worker")
    if (
        not args.parent.is_file()
        or args.output.exists()
        or not all(Path(t.split("::")[0]).is_file() for t in SUITE)
    ):
        parser.error("Run from the checkout with an existing parent database and a new output directory")
    dest = args.output.resolve()
    dest.mkdir(mode=0o700)
    folder = dest / "workers"
    folder.mkdir(mode=0o700)
    # The original suite exercises the normal launcher. The supplemental
    # Linux pass uses its existing isolated exec fallback so each worker
    # can flush coverage on exit. Fork workers terminate with os._exit.
    with (
        patch.object(sandbox, "subprocess", _MeasuredProcess(folder)),
        patch.object(sandbox, "_shared_zygote", side_effect=sandbox._ZygoteLost),
    ):
        code = pytest.main(
            ["-q", "-m", "not live and not pg and not performance", "-p", "no:cacheprovider", *SUITE]
        )
    if code:
        return int(code)
    print(json.dumps(merge(args.parent.resolve(), folder, dest)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
