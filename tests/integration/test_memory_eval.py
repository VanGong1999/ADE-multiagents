"""FR-29.5 evaluation harness invariants on a small run: no leaks, no auto-accept, harm is visible."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.integration
REPO = Path(__file__).resolve().parents[2]


def test_memory_eval_reports_utility_harm_and_zero_leaks(tmp_path: Path) -> None:
    out = tmp_path / "memory-eval.json"
    subprocess.run(
        [sys.executable, str(REPO / "tools" / "memory_eval.py"), "--docs", "2", "--out", str(out)],
        check=True,
        capture_output=True,
        timeout=600,
    )
    r = json.loads(out.read_text(encoding="utf-8"))
    cond = r["conditions"]
    assert cond["no_memory"]["hit_rate"] == 0 and cond["no_memory"]["signer_accuracy"] == 0
    assert cond["approved_memory"]["signer_accuracy"] == 1 and cond["approved_memory"]["false_recall"] == 0
    assert cond["approved_wrong_memory"]["harmful_fill_fields"] == 2
    assert all(c["memory_fields_auto_accepted"] == 0 for c in cond.values())
    assert all(c["negative_transfer_fields"] == 0 for c in cond.values())
    leaks = {
        k: v for k, v in r["leak_checks"].items() if k.endswith("_applications") or k.endswith("_accepted")
    }
    assert leaks and all(v == 0 for v in leaks.values())
    assert set(r["write_path_refusals"].values()) <= {"MEMORY_KIND_FORBIDDEN", "MEMORY_CONTENT_REFUSED"}
    assert r["conditions"]["no_memory"]["review_seconds"] is None and "review_seconds" in r["not_run"]
