"""Experiment registry and run manifests (FR-20.7, FR-24.4).

The registry is an append-only JSONL file. A hypothesis, primary metric, strata, budget and decision
rule must be registered before any run; every run, including failed or discarded ones, is appended with
its manifest, so the best score cannot be reported alone. Registered plans are immutable: a changed
plan needs a new experiment id.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


class RegistryError(Exception):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code


@dataclass(frozen=True)
class Preregistration:
    experiment_id: str
    hypothesis: str
    primary_metric: str
    conditions: tuple[str, ...]
    strata: tuple[str, ...]
    budget: dict[str, Any]
    decision_rule: str
    dataset: str
    split: str

    def digest(self) -> str:
        return hashlib.sha256(json.dumps(asdict(self), sort_keys=True).encode()).hexdigest()


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _entries(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def _append(path: Path, entry: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n")


def register(path: Path, plan: Preregistration) -> dict[str, Any]:
    if plan.split == "test" and not plan.decision_rule:
        raise RegistryError("DECISION_RULE_REQUIRED", "test-split runs need a pre-declared decision rule")
    for e in _entries(path):
        if e["kind"] == "preregistration" and e["experiment_id"] == plan.experiment_id:
            if e["plan_digest"] != plan.digest():
                raise RegistryError("PLAN_IMMUTABLE", f"{plan.experiment_id} already registered differently")
            return e
    entry = {"kind": "preregistration", "registered_at": _now(), "plan_digest": plan.digest()} | asdict(plan)
    _append(path, entry)
    return entry


def record_run(
    path: Path, experiment_id: str, manifest: dict[str, Any], summary: dict[str, Any]
) -> dict[str, Any]:
    reg = [
        e for e in _entries(path) if e["kind"] == "preregistration" and e["experiment_id"] == experiment_id
    ]
    if not reg:
        raise RegistryError("NOT_PREREGISTERED", experiment_id)
    if manifest.get("started_at", "") < reg[0]["registered_at"]:
        raise RegistryError("RUN_BEFORE_REGISTRATION", experiment_id)
    attempt = 1 + sum(1 for e in _entries(path) if e["kind"] == "run" and e["experiment_id"] == experiment_id)
    entry = {
        "kind": "run",
        "experiment_id": experiment_id,
        "attempt": attempt,
        "plan_digest": reg[0]["plan_digest"],
        "recorded_at": _now(),
        "manifest": manifest,
        "summary": summary,
    }
    _append(path, entry)
    return entry


def file_digest(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()[:16]
    except OSError:
        return None


def tree_digest(root: Path, pattern: str = "*") -> str:
    h = hashlib.sha256()
    for p in sorted(root.rglob(pattern)):
        if p.is_file():
            h.update(str(p.relative_to(root)).encode())
            h.update(hashlib.sha256(p.read_bytes()).digest())
    return h.hexdigest()[:16]


def git_state(repo: Path) -> dict[str, Any]:
    git = shutil.which("git")

    def run(*args: str) -> str | None:
        if git is None:
            return None
        try:
            out = subprocess.run(
                [git, *args], cwd=repo, capture_output=True, text=True, timeout=10, check=True
            )
        except (OSError, subprocess.SubprocessError):
            return None
        return out.stdout.strip()

    status = run("status", "--porcelain", "--untracked-files=no")
    return {"commit": run("rev-parse", "HEAD"), "dirty": None if status is None else bool(status)}


def run_manifest(
    repo: Path,
    *,
    command: list[str],
    seed: int,
    mock: bool,
    dataset: dict[str, Any],
    fingerprints: dict[str, Any],
    started_at: str,
) -> dict[str, Any]:
    return {
        "started_at": started_at,
        "git": git_state(repo),
        "lock_digest": file_digest(repo / "uv.lock"),
        "command": command,
        "seed": seed,
        "mock": mock,
        "dataset": dataset,
        "fingerprints": fingerprints,
        "host": {
            "python": sys.version.split()[0],
            "platform": platform.platform(terse=True),
            "cpu_count": os.cpu_count(),
        },
    }


def finish(manifest: dict[str, Any], exit_code: int) -> dict[str, Any]:
    return manifest | {"finished_at": _now(), "exit_code": exit_code}
