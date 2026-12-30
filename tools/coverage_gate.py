"""FR-13 coverage gate from ``coverage json`` output: core packages >= 90 % line coverage, everything
>= 80 %. Prints per-package numbers so a miss points at the package, and exits 1 below either target.

Usage: ``python tools/coverage_gate.py var/coverage.json``."""

from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path

CORE = (
    "domain",
    "storage",
    "pipeline",
    "agent_runtime",
    "identity",
    "intake",
    "egress",
    "grounding",
    "calibration",
)
CORE_TARGET, GLOBAL_TARGET = 90.0, 80.0


def package_of(path: str) -> str:
    parts = Path(path).parts
    i = parts.index("omniocr") if "omniocr" in parts else -1
    return parts[i + 1] if 0 <= i < len(parts) - 2 else "(root)"


def main(argv: list[str]) -> int:
    data = json.loads(Path(argv[0]).read_text())
    root = Path("src/omniocr")
    # coverage.py discovers importable modules. Alembic scripts outside packages
    # are also counted whenever observed by the parent test process.
    available = {str(path) for path in root.rglob("*.py")}
    required = {name for name in available if Path(name).with_name("__init__.py").is_file()}
    files = data["files"]
    if not required or required - files.keys() or files.keys() - available:
        print("Coverage file inventory differs from this checkout", file=sys.stderr)
        return 2
    per: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for path, f in files.items():
        s = f["summary"]
        covered, statements = s["covered_lines"], s["num_statements"]
        if type(covered) is not int or type(statements) is not int or not 0 <= covered <= statements:
            print(f"Invalid coverage counts for {path}", file=sys.stderr)
            return 2
        per[package_of(path)][0] += s["covered_lines"]
        per[package_of(path)][1] += s["num_statements"]

    if any(not per[p][1] for p in CORE):
        print("Missing core package observations", file=sys.stderr)
        return 2

    def pct(c: int, n: int) -> float:
        return 100.0 * c / n if n else 100.0

    core = [sum(per[p][i] for p in CORE if p in per) for i in (0, 1)]
    total = [sum(v[i] for v in per.values()) for i in (0, 1)]
    core_pct, total_pct = round(pct(*core), 2), round(pct(*total), 2)
    core_met, global_met = 100 * core[0] >= CORE_TARGET * core[1], 100 * total[0] >= GLOBAL_TARGET * total[1]
    report = {
        "packages": {p: round(pct(*v), 1) for p, v in sorted(per.items())},
        "core": {"packages": list(CORE), "percent": core_pct, "target": CORE_TARGET, "met": core_met},
        "global": {"percent": total_pct, "target": GLOBAL_TARGET, "met": global_met},
    }
    print(json.dumps(report, indent=1))
    return 0 if core_met and global_met else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
