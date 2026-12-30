"""Benchmark Arena (FR-20.9): imported evaluation reports, compared within one frozen dataset manifest.

A report is the JSON written by the evaluation tools (counts and metrics only, no document text). The
arena never computes new numbers from documents: it reads each condition's metrics, marks the Pareto
front (quality higher, cost lower), carries the paired comparisons with their CIs, and shows the exact
rerun command. Without ground truth no accuracy figure is shown, only the reason."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from omniocr.evaluation.batch_report import BatchReport

MAX_REPORT_BYTES = 5_000_000
QUALITY = {
    "field_em": ("fields", "exact_match"),
    "critical_em": ("critical_fields", "exact_match"),
    "teds": ("structure", "tables", "teds_mean"),
    "grounded_f1": ("structure", "grounded_fields", "f1"),
}
LOWER_IS_BETTER_QUALITY = {"cer": ("cer", "micro")}
COST = {
    "latency_p50": ("latency_seconds", "p50"),
    "latency_p95": ("latency_seconds", "p95"),
    "invocations": ("process", "invocations"),
}
NO_TRUTH = "no ground truth in this dataset: accuracy is not reported"
_ID = re.compile(r"^bm_[0-9a-f]{16}$")
_TENANT = re.compile(r"^[A-Za-z0-9_]{1,40}$")


class ArenaError(ValueError):
    def __init__(self, status: int, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.status, self.code, self.detail = status, code, detail


def _get(d: Any, path: tuple[str, ...]) -> Any:
    for k in path:
        if not isinstance(d, dict):
            return None
        d = d.get(k)
    return d


def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, int | float) and not isinstance(v, bool) else None


def validate_report(raw: bytes) -> dict[str, Any]:
    if len(raw) > MAX_REPORT_BYTES:
        raise ArenaError(413, "REPORT_TOO_LARGE")
    try:
        obj = json.loads(raw)
    except ValueError as exc:
        raise ArenaError(422, "REPORT_INVALID", "not JSON") from exc
    if not isinstance(obj, dict):
        raise ArenaError(422, "REPORT_INVALID", "not an object")
    if isinstance(obj.get("dataset"), str):
        try:
            batch = BatchReport.model_validate(obj)
        except ValidationError as exc:
            raise ArenaError(422, "REPORT_INVALID", "invalid batch field receipts") from exc
        return {
            "dataset": {"ref": batch.dataset},
            "scope": batch.scope,
            "conditions": {},
            "batch": batch.model_dump(include={"critical", "files", "ocr"}),
        }
    man = obj.get("run_manifest")
    cmd = _get(man, ("command",))
    if not isinstance(cmd, list) or not cmd or not all(isinstance(c, str) for c in cmd):
        raise ArenaError(422, "REPORT_INVALID", "run_manifest.command missing")
    if not isinstance(_get(man, ("git", "commit")), str):
        raise ArenaError(422, "REPORT_INVALID", "run_manifest.git.commit missing")
    if not isinstance(_get(obj, ("dataset", "ref")), str):
        raise ArenaError(422, "REPORT_INVALID", "dataset.ref missing")
    conds = obj.get("conditions")
    if not isinstance(conds, dict) or not conds:
        raise ArenaError(422, "REPORT_INVALID", "conditions missing")
    for name, c in conds.items():
        if not isinstance(c, dict) or not isinstance(c.get("documents"), int):
            raise ArenaError(422, "REPORT_INVALID", f"condition {name} has no document count")
    return obj


def pareto(points: dict[str, tuple[float | None, float | None]]) -> list[str]:
    """Names not dominated on (quality higher, cost lower); points missing either value are excluded."""
    known = {k: (q, c) for k, (q, c) in points.items() if q is not None and c is not None}
    front = []
    for k, (q, c) in known.items():
        dominated = any(
            (q2 >= q and c2 <= c) and (q2 > q or c2 < c) for k2, (q2, c2) in known.items() if k2 != k
        )
        if not dominated:
            front.append(k)
    return sorted(front)


def _critical_test_fields(condition: dict[str, Any]) -> list[dict[str, Any]]:
    fields = _get(condition, ("critical_field_counts_by_split_and_path", "test"))
    if not isinstance(fields, dict):
        return []
    rows = []
    for path, counts in sorted(fields.items()):
        if not isinstance(counts, dict) or not counts:
            continue
        if any(type(n) is not int or n < 0 for n in counts.values()):
            continue
        columns = ("strict_match", "normalized_only_match", "wrong", "missing", "inserted")
        row = {col: counts.get(col, 0) for col in columns}
        if row["strict_match"] + row["normalized_only_match"] != counts.get("correct", 0):
            continue
        rows.append({"path": path, **row})
    return rows


def view(report: dict[str, Any], quality: str = "field_em", cost: str = "latency_p50") -> dict[str, Any]:
    if quality not in QUALITY:
        raise ArenaError(422, "UNKNOWN_METRIC", quality)
    if cost not in COST:
        raise ArenaError(422, "UNKNOWN_METRIC", cost)
    if "batch" in report and not report["conditions"]:
        return {"dataset": report["dataset"]["ref"], "scope": report["scope"], "batch": report["batch"]}
    rows = []
    points: dict[str, tuple[float | None, float | None]] = {}
    for name, c in sorted(report["conditions"].items()):
        has_truth = (_num(_get(c, ("fields", "truth_fields"))) or 0) > 0
        metrics: dict[str, float | None] = {}
        for m, path in {**QUALITY, **LOWER_IS_BETTER_QUALITY}.items():
            metrics[m] = _num(_get(c, path)) if has_truth else None
        costs = {m: _num(_get(c, path)) for m, path in COST.items()}
        points[name] = (metrics[quality], costs[cost])
        rows.append(
            {
                "condition": name,
                "documents": c["documents"],
                "pages": _num(c.get("pages")),
                "has_ground_truth": has_truth,
                "critical_test_fields": _critical_test_fields(c) if has_truth else [],
                "accuracy_note": None if has_truth else NO_TRUTH,
                "quality": metrics,
                "cost": costs,
                "critical_auto_accepted_wrong": _get(c, ("process", "critical_auto_accepted_wrong")),
            }
        )
    front = pareto(points)
    for r in rows:
        r["pareto"] = r["condition"] in front
    comparisons = [
        {
            "id": k,
            "a": v.get("a"),
            "b": v.get("b"),
            "metric": v.get("metric"),
            "absolute_change": _num(v.get("absolute_change")),
            "ci95": v.get("ci95"),
            "n_clusters": v.get("n_clusters"),
            "status": v.get("status"),
        }
        for k, v in sorted((_get(report, ("comparisons", "test")) or {}).items())
        if isinstance(v, dict)
    ]
    man = report["run_manifest"]
    return {
        "dataset": report["dataset"]["ref"],
        "scope": report.get("scope"),
        "generated_at": report.get("generated_at"),
        "axes": {"quality": quality, "cost": cost},
        "conditions": rows,
        "pareto": front,
        "comparisons": comparisons,
        "comparison_note": report.get("comparison_note"),
        "not_run": report.get("not_run") or {},
        "rerun": {
            "command": " ".join(man["command"]),
            "commit": man["git"]["commit"],
            "dirty": _get(man, ("git", "dirty")),
            "seed": man.get("seed"),
        },
    }


class BenchmarkStore:
    """Reports per tenant under ``var/benchmarks/<tenant>/``; IDs are content hashes, so a re-import of
    the same report is idempotent and a stored report is never rewritten."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def _dir(self, tenant_id: str) -> Path:
        if not _TENANT.match(tenant_id):
            raise ArenaError(400, "BAD_TENANT")
        return self.root / tenant_id

    def put(self, tenant_id: str, raw: bytes) -> dict[str, Any]:
        obj = validate_report(raw)
        bid = "bm_" + hashlib.sha256(raw).hexdigest()[:16]
        d = self._dir(tenant_id)
        d.mkdir(parents=True, exist_ok=True)
        path = d / f"{bid}.json"
        created = not path.exists()
        if created:
            tmp = d / f".{bid}.tmp"
            tmp.write_bytes(raw)
            tmp.replace(path)
        return self._meta(bid, obj) | {"created": created}

    def get(self, tenant_id: str, bid: str) -> dict[str, Any]:
        if not _ID.match(bid):
            raise ArenaError(404, "NOT_FOUND")
        path = self._dir(tenant_id) / f"{bid}.json"
        if not path.exists():
            raise ArenaError(404, "NOT_FOUND")
        return validate_report(path.read_bytes())

    def list(self, tenant_id: str) -> list[dict[str, Any]]:
        d = self._dir(tenant_id)
        if not d.exists():
            return []
        out = [self._meta(p.stem, validate_report(p.read_bytes())) for p in sorted(d.glob("bm_*.json"))]
        return sorted(out, key=lambda m: (m["generated_at"] or "", m["benchmark_id"]), reverse=True)

    @staticmethod
    def _meta(bid: str, obj: dict[str, Any]) -> dict[str, Any]:
        return {
            "benchmark_id": bid,
            "dataset": obj["dataset"]["ref"],
            "scope": obj.get("scope"),
            "generated_at": obj.get("generated_at"),
            "conditions": sorted(obj["conditions"]),
            **(
                {"ocr_metric": obj["batch"]["ocr"]["metric"], "micro_cer": obj["batch"]["ocr"]["micro_cer"]}
                if obj.get("batch", {}).get("ocr")
                else {}
            ),
        }
