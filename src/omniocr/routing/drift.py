"""Production drift and safe defaults (FR-36.6).

A ``DriftBaseline`` is a frozen local snapshot of what the calibrated system has seen: the share of
each category per dimension (input source, layout family, language) plus the exact model lineages
and policy version. Two checks contract behaviour, never expand it:

* ``job_drift`` — the job uses a category outside the baseline's support, an unseen model lineage or
  a different policy version.
* ``window_drift`` — over a window of recent jobs, the total variation distance of a dimension
  exceeds its threshold; a window too small to measure is reported as unknown, not as stable.

Detected drift turns off auto-acceptance and automatic repair re-reads (diagnoses go to people); an
unmeasured or too-small window or a missing baseline keeps auto-acceptance off. Reasons are always
kept. Nothing here enables a model or writes policy: a new lineage only ever appears as a reason to
fall back."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

DIMENSIONS = ("source", "layout", "language")
DRIFT_BASELINE_FILE = "drift-baseline.json"


class DriftBaseline(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    baseline_id: str = Field(min_length=1)
    dataset_ref: str = Field(min_length=1)
    jobs: int = Field(ge=1)
    shares: dict[str, dict[str, float]]
    model_lineages: frozenset[str]
    policy_version: str
    min_support: float = Field(default=0.02, gt=0, lt=1)
    max_tvd: float = Field(default=0.2, gt=0, le=1)
    min_window: int = Field(default=30, ge=1)


@dataclass(frozen=True)
class JobFeatures:
    source: str
    layouts: frozenset[str]
    language: str
    model_lineages: frozenset[str]
    policy_version: str

    def categories(self) -> dict[str, frozenset[str]]:
        return {
            "source": frozenset({self.source}),
            "layout": self.layouts,
            "language": frozenset({self.language}),
        }


@dataclass
class SafeDefaults:
    auto_accept_allowed: bool
    auto_repair_allowed: bool
    reasons: list[str] = field(default_factory=list)
    baseline_id: str | None = None

    def to_json(self) -> dict[str, object]:
        return {
            "auto_accept_allowed": self.auto_accept_allowed,
            "auto_repair_allowed": self.auto_repair_allowed,
            "reasons": self.reasons,
            "baseline_id": self.baseline_id,
        }


def source_of(media_type: str, has_text_layer: bool | None) -> str:
    if media_type == "application/pdf":
        return "pdf_text" if has_text_layer else "pdf_scan" if has_text_layer is False else "pdf_unknown"
    return "image" if media_type.startswith("image/") else "other"


def job_drift(baseline: DriftBaseline, job: JobFeatures) -> list[str]:
    reasons = []
    for dim, cats in job.categories().items():
        seen = baseline.shares.get(dim, {})
        reasons += [
            f"out_of_support:{dim}={c}" for c in sorted(cats) if seen.get(c, 0.0) < baseline.min_support
        ]
    reasons += [f"unseen_model:{m}" for m in sorted(job.model_lineages - baseline.model_lineages)]
    if job.policy_version != baseline.policy_version:
        reasons.append(f"policy_changed:{baseline.policy_version}->{job.policy_version}")
    return reasons


def shares(window: Iterable[JobFeatures]) -> dict[str, dict[str, float]]:
    counts: dict[str, defaultdict[str, float]] = {d: defaultdict(float) for d in DIMENSIONS}
    for job in window:
        for dim, cats in job.categories().items():
            for c in cats:
                counts[dim][c] += 1.0 / len(cats)
    return {d: {k: v / total for k, v in c.items()} for d, c in counts.items() if (total := sum(c.values()))}


def tvd(a: Mapping[str, float], b: Mapping[str, float]) -> float:
    return 0.5 * sum(abs(a.get(k, 0.0) - b.get(k, 0.0)) for k in set(a) | set(b))


@dataclass(frozen=True)
class WindowReport:
    jobs: int
    status: str  # stable / drifted / unknown
    distances: dict[str, float]
    reasons: tuple[str, ...]


def window_drift(baseline: DriftBaseline, window: list[JobFeatures]) -> WindowReport:
    if len(window) < baseline.min_window:
        return WindowReport(
            len(window), "unknown", {}, (f"window_too_small:{len(window)}<{baseline.min_window}",)
        )
    current = shares(window)
    dist = {d: round(tvd(baseline.shares.get(d, {}), current.get(d, {})), 4) for d in DIMENSIONS}
    reasons = tuple(f"tvd:{d}={v}>{baseline.max_tvd}" for d, v in dist.items() if v > baseline.max_tvd)
    return WindowReport(len(window), "drifted" if reasons else "stable", dist, reasons)


def safe_defaults(
    baseline: DriftBaseline | None, job: JobFeatures, window: WindowReport | None = None
) -> SafeDefaults:
    if baseline is None:
        return SafeDefaults(False, True, ["no_drift_baseline"])
    drifted = job_drift(baseline, job)
    unknown: list[str] = []
    if window is None:
        unknown.append("window_not_measured")
    elif window.status == "drifted":
        drifted += ["window_drifted", *window.reasons]
    elif window.status == "unknown":
        unknown += ["window_unknown", *window.reasons]
    return SafeDefaults(not drifted and not unknown, not drifted, drifted + unknown, baseline.baseline_id)


def build_baseline(
    baseline_id: str, dataset_ref: str, jobs: list[JobFeatures], **limits: Any
) -> DriftBaseline:
    policies = {j.policy_version for j in jobs}
    if not jobs or len(policies) != 1:
        raise ValueError("a baseline needs jobs from exactly one policy version")
    return DriftBaseline(
        baseline_id=baseline_id,
        dataset_ref=dataset_ref,
        jobs=len(jobs),
        shares=shares(jobs),
        model_lineages=frozenset().union(*(j.model_lineages for j in jobs)),
        policy_version=policies.pop(),
        **limits,
    )


def features_from_json(f: Mapping[str, Any]) -> JobFeatures:
    return JobFeatures(
        f["source"],
        frozenset(f["layouts"]),
        f["language"],
        frozenset(f["model_lineages"]),
        f["policy_version"],
    )


def load_baseline(path: Path) -> DriftBaseline | None:
    return DriftBaseline.model_validate_json(path.read_text()) if path.is_file() else None
