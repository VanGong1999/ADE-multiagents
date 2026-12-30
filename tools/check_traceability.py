"""Validate the requirements baseline, the traceability copy and the slice ledger.

Exit code 0 when consistent, 1 when any finding exists.
"""

from __future__ import annotations

import csv
import re
import sys
from collections import Counter
from collections.abc import Iterable
from pathlib import Path

VALID_STATUS = {"PLANNED", "IMPLEMENTED", "VERIFIED", "BLOCKED", "NOT_RUN"}
ROOT_COLUMNS = [
    "id",
    "priority",
    "phase",
    "description",
    "code_paths",
    "test_ids",
    "evidence_path",
    "status",
    "blocker",
]
SLICE_COLUMNS = ["slice_id", "parent_id", "phase", "status", "test_ids", "evidence_path", "note"]


def _read(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with path.open(encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        return list(reader.fieldnames or []), list(reader)


def _split(value: str) -> list[str]:
    return [p.strip() for p in value.replace("|", ";").split(";") if p.strip()]


def _path_part(ref: str) -> str:
    return ref.split("::", 1)[0]


def check(root: Path, trace: Path, slices: Path | None, repo: Path) -> list[str]:
    findings: list[str] = []
    root_cols, root_rows = _read(root)
    trace_cols, trace_rows = _read(trace)
    if root_cols != ROOT_COLUMNS:
        findings.append(f"root columns changed: {root_cols}")
    if trace_cols != ROOT_COLUMNS:
        findings.append(f"traceability columns differ: {trace_cols}")

    root_ids = [r["id"] for r in root_rows]
    trace_ids = [r["id"] for r in trace_rows]
    for label, ids in (("root", root_ids), ("traceability", trace_ids)):
        dupes = sorted({i for i in ids if ids.count(i) > 1})
        if dupes:
            findings.append(f"{label} duplicate ids: {dupes}")
    missing = sorted(set(root_ids) - set(trace_ids))
    if missing:
        findings.append(f"traceability missing root ids: {missing}")

    root_by_id = {r["id"]: r for r in root_rows}
    for row in trace_rows:
        rid = row["id"]
        base = root_by_id.get(rid)
        if base is not None and base["priority"] != row["priority"]:
            findings.append(f"{rid}: priority {row['priority']} differs from baseline {base['priority']}")
        findings.extend(_check_status(rid, row, repo))

    if slices is not None:
        if not slices.exists():
            findings.append(f"slice ledger missing: {slices}")
        else:
            slice_cols, slice_rows = _read(slices)
            if slice_cols != SLICE_COLUMNS:
                findings.append(f"slice columns differ: {slice_cols}")
            seen: set[str] = set()
            for row in slice_rows:
                sid = row["slice_id"]
                if sid in seen:
                    findings.append(f"duplicate slice {sid}")
                seen.add(sid)
                if row["parent_id"] not in root_by_id:
                    findings.append(f"slice {sid}: unknown parent {row['parent_id']}")
                findings.extend(_check_status(sid, row, repo, code_required=False))
    gates = {rid for rid in root_ids if re.fullmatch(r"G[0-9]+", rid)}
    if gates:
        findings.extend(_check_gates(gates, trace_rows, repo / "docs/audit/release.md"))
    return findings


def _check_gates(gates: set[str], rows: list[dict[str, str]], audit: Path) -> Iterable[str]:
    """Check recorded verdicts without treating code completion as release approval."""
    if not audit.is_file():
        yield "missing release audit"
        return
    lines = audit.read_text(encoding="utf-8").splitlines()
    recorded: dict[str, str] = {}
    for line in lines:
        match = re.match(r"^\|\s*(G[0-9]+)\b[^|]*\|\s*\*\*(\w+)\*\*", line)
        if match:
            gate, status = match.groups()
            if gate in recorded:
                yield f"{gate}: duplicate release verdict"
            recorded[gate] = status
    for gate in sorted(gates.symmetric_difference(recorded)):
        yield f"{gate}: missing or unexpected release gate"
    expected = {}
    for row in rows:
        gate = row["id"]
        if gate not in gates:
            continue
        status = row["status"]
        if status == "VERIFIED":
            status = "PASS"
        elif status == "IMPLEMENTED" and row["blocker"].startswith("FAIL:"):
            status = "FAIL"
        elif status in ("IMPLEMENTED", "PLANNED"):
            status = "NOT_RUN"
        expected[gate] = status
        if recorded.get(gate) != status:
            yield f"{gate}: release verdict {recorded.get(gate)} disagrees with trace ({status})"
    counts = Counter(expected.values())
    summary = " · ".join(f"{status} {counts[status]}" for status in ("PASS", "FAIL", "BLOCKED", "NOT_RUN"))
    if [line for line in lines if re.match(r"^PASS \d+ · FAIL ", line)] != [summary]:
        yield f"release summary should read {summary}"


def _check_status(rid: str, row: dict[str, str], repo: Path, code_required: bool = True) -> Iterable[str]:
    status = row.get("status", "")
    if status not in VALID_STATUS:
        yield f"{rid}: invalid status {status!r}"
        return
    if status == "BLOCKED" and not row.get("blocker", row.get("note", "")).strip():
        yield f"{rid}: BLOCKED without blocker"
    if status == "VERIFIED":
        required = ["test_ids", "evidence_path"] + (["code_paths"] if code_required else [])
        for col in required:
            if not row.get(col, "").strip():
                yield f"{rid}: VERIFIED without {col}"
        for col in (["code_paths"] if code_required else []) + ["evidence_path"]:
            for ref in _split(row.get(col, "")):
                if not (repo / _path_part(ref)).exists():
                    yield f"{rid}: {col} reference not found: {ref}"


def main(argv: list[str] | None = None) -> int:
    repo = Path(argv[0]) if argv else Path(__file__).resolve().parents[1]
    findings = check(
        repo / "REQUIREMENTS.csv",
        repo / "docs" / "requirements-traceability.csv",
        repo / "docs" / "requirements-slices.csv",
        repo,
    )
    for f in findings:
        print(f"FINDING {f}")
    print(f"traceability check: {len(findings)} finding(s)")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
