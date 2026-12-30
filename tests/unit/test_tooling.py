from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]
HEADER = "id,priority,phase,description,code_paths,test_ids,evidence_path,status,blocker\n"
SLICE_HEADER = "slice_id,parent_id,phase,status,test_ids,evidence_path,note\n"


def _load():
    spec = importlib.util.spec_from_file_location(
        "check_traceability", REPO / "tools" / "check_traceability.py"
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _write(tmp: Path, root: str, trace: str, slices: str = SLICE_HEADER) -> tuple[Path, Path, Path]:
    (tmp / "docs").mkdir(exist_ok=True)
    r, t, s = tmp / "REQUIREMENTS.csv", tmp / "docs" / "requirements-traceability.csv", tmp / "docs" / "s.csv"
    r.write_text(HEADER + root, encoding="utf-8")
    t.write_text(HEADER + trace, encoding="utf-8")
    s.write_text(slices, encoding="utf-8")
    return r, t, s


def test_cv_register_doc_matches_registry() -> None:
    proc = subprocess.run(
        [sys.executable, str(REPO / "tools" / "cv_register.py"), "--check"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def test_repository_matrix_is_consistent() -> None:
    proc = subprocess.run(
        [sys.executable, str(REPO / "tools" / "check_traceability.py")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout


def test_verified_without_evidence_fails(tmp_path: Path) -> None:
    mod = _load()
    row = "FR-01,P0,3,x,,,,VERIFIED,\n"
    r, t, s = _write(tmp_path, "FR-01,P0,3,x,,,,PLANNED,\n", row)
    findings = mod.check(r, t, s, tmp_path)
    assert any("VERIFIED without evidence_path" in f for f in findings)
    assert any("VERIFIED without code_paths" in f for f in findings)


def test_verified_with_missing_file_fails(tmp_path: Path) -> None:
    mod = _load()
    row = "FR-01,P0,3,x,src/nope.py,tests/t.py::test_a,docs/e.txt,VERIFIED,\n"
    r, t, s = _write(tmp_path, "FR-01,P0,3,x,,,,PLANNED,\n", row)
    findings = mod.check(r, t, s, tmp_path)
    assert any("reference not found: src/nope.py" in f for f in findings)


def test_verified_with_real_evidence_passes(tmp_path: Path) -> None:
    mod = _load()
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("")
    (tmp_path / "e.txt").write_text("exit 0")
    row = "FR-01,P0,3,x,src/a.py,tests/t.py::test_a,e.txt,VERIFIED,\n"
    r, t, s = _write(tmp_path, "FR-01,P0,3,x,,,,PLANNED,\n", row)
    assert mod.check(r, t, s, tmp_path) == []


def test_missing_row_priority_drift_and_blocked(tmp_path: Path) -> None:
    mod = _load()
    r, t, s = _write(
        tmp_path, "FR-01,P0,3,x,,,,PLANNED,\nFR-02,P1,3,y,,,,PLANNED,\n", "FR-02,P2,3,y,,,,BLOCKED,\n"
    )
    findings = mod.check(r, t, s, tmp_path)
    assert any("missing root ids" in f for f in findings)
    assert any("priority P2 differs" in f for f in findings)
    assert any("BLOCKED without blocker" in f for f in findings)


def test_slice_parent_and_status(tmp_path: Path) -> None:
    mod = _load()
    slices = SLICE_HEADER + "FR-99#S@P1,FR-99,1,PLANNED,,,\nFR-01#S@P1,FR-01,1,DONE,,,\n"
    r, t, s = _write(tmp_path, "FR-01,P0,3,x,,,,PLANNED,\n", "FR-01,P0,3,x,,,,PLANNED,\n", slices)
    findings = mod.check(r, t, s, tmp_path)
    assert any("unknown parent FR-99" in f for f in findings)
    assert any("invalid status 'DONE'" in f for f in findings)


def test_field_location_uses_role_page_visibility_and_granularity(monkeypatch) -> None:
    monkeypatch.syspath_prepend(str(REPO / "tools"))
    from batch_parse_eval import _field_location

    polygon = [[0, 0], [100, 0], [100, 20], [0, 20]]
    page = {"width_px": 200, "height_px": 200}
    line = {"text": "合同编号：12345", "polygon_px": polygon}
    truth = {"pages": [page | {"page_index": 0, "lines": [line]}]}
    reference = {"verified": True, "polygon": polygon, "granularity": "line", "page_index": 0}

    def score(ref, key="contract_no"):
        return _field_location(key, "12345", truth, {0: page}, [ref])

    assert score(reference) == {"status": "matched", "best_iou": 1}
    assert score(reference | {"page_index": 1}) == {"status": "low_overlap", "best_iou": 0}
    assert score(reference | {"verified": False}) == {"status": "no_box", "best_iou": None}
    assert score(reference, key="invoice_no")["status"] == "unannotated"
    assert score(reference | {"granularity": "word"})["best_iou"] < 1
    line["visible"] = False
    assert score(reference) == {"status": "occluded", "best_iou": None}


def test_release_gate_table_must_match_trace_and_summary(tmp_path: Path) -> None:
    mod = _load()
    trace = "G1,P0,6,x,,,,BLOCKED,no labels\nG2,P0,6,x,,,,IMPLEMENTED,FAIL: score below target\n"
    r, t, s = _write(tmp_path, trace, trace)
    audit = tmp_path / "docs/audit/release.md"
    assert mod.check(r, t, s, tmp_path)
    audit.parent.mkdir()
    table = "| G1 x | **BLOCKED** | x | y |\n| G2 y | **FAIL** | x | y |\n"
    summary = "PASS 0 · FAIL 1 · BLOCKED 1 · NOT_RUN 0"
    audit.write_text(table + summary)
    assert mod.check(r, t, s, tmp_path) == []
    for invalid in (
        table.replace("BLOCKED", "NOT_RUN") + summary,
        table + table + summary,
        table.splitlines(keepends=True)[0] + summary,
        table + summary.replace("BLOCKED 1", "BLOCKED 0"),
        table + "| G3 x | **PASS** | x | y |\n" + summary,
        table.replace("FAIL", "PASS") + summary,
    ):
        audit.write_text(invalid)
        assert mod.check(r, t, s, tmp_path)
