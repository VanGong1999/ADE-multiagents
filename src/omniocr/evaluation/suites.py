"""Pinned benchmark suites and their reporting rules (FR-32.6).

Every suite states where its numbers come from - ``self_reported`` (a vendor article), ``public_third_party``
(a published leaderboard) or ``local_measured`` (run here) - and the three are never pooled. A local suite is
only valid with a pinned commit, an allowed data licence and a pinned evaluator; an external suite without
an approved download/licence is a reference entry with the reason it was not run. Table quality is always
reported as a pair: the score on documents where a table was detected *and* the coverage over all samples,
plus the end-to-end score that counts undetected documents as zero - a conditional score is never shown
alone. Slices are bucketed by long-array rows, table complexity, seals/signatures, source domain and
language."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Literal

SourceKind = Literal["self_reported", "public_third_party", "local_measured"]
LOCAL_LICENSES = frozenset({"omniocr-synthetic-generated"})


class SuiteError(ValueError):
    pass


@dataclass(frozen=True)
class SuiteSpec:
    suite_id: str
    source_kind: SourceKind
    title: str
    url: str | None = None
    commit: str | None = None
    data_license: str | None = None
    evaluator: str | None = None
    evaluator_version: str | None = None
    status: Literal["pinned", "reference_only"] = "pinned"
    reason: str | None = None

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


def validate_suite(s: SuiteSpec) -> SuiteSpec:
    if s.status == "reference_only":
        if not s.reason:
            raise SuiteError(f"{s.suite_id}: a reference-only suite must say why it was not run")
        return s
    if s.source_kind != "local_measured":
        raise SuiteError(f"{s.suite_id}: only local suites are run here; external numbers are cited")
    missing = [k for k in ("commit", "data_license", "evaluator", "evaluator_version") if not getattr(s, k)]
    if missing:
        raise SuiteError(f"{s.suite_id}: unpinned {missing}")
    if s.data_license not in LOCAL_LICENSES:
        raise SuiteError(f"{s.suite_id}: licence {s.data_license} is not approved for local runs")
    return s


NOT_APPROVED = "dataset download/licence and network egress are not approved for this environment"
EXTERNAL: tuple[SuiteSpec, ...] = (
    SuiteSpec(
        "pulsebench-tab",
        "public_third_party",
        "PulseBench-Tab",
        "https://github.com/Pulse-Software-Corp/PulseBench-Tab",
        status="reference_only",
        reason=NOT_APPROVED,
    ),
    SuiteSpec(
        "realdocbench",
        "self_reported",
        "RealDocBench (vendor-reported results)",
        "https://landing.ai/blog/realdocbench-results-landingai",
        status="reference_only",
        reason=NOT_APPROVED + "; vendor-reported numbers are cited, never pooled with local runs",
    ),
    SuiteSpec(
        "extractbench",
        "public_third_party",
        "ExtractBench",
        "https://github.com/run-llama/ExtractBench",
        status="reference_only",
        reason=NOT_APPROVED,
    ),
)


def paired_table(per_doc: list[tuple[bool, float | None]]) -> dict[str, Any]:
    """``(table_detected, score)`` per sample. Returns conditional score, coverage and end-to-end score
    together; an undetected sample scores zero end-to-end and is excluded from the conditional mean."""
    n = len(per_doc)
    det = [s for d, s in per_doc if d and s is not None]
    return {
        "samples": n,
        "detected": len(det),
        "coverage": len(det) / n if n else None,
        "conditional_score": sum(det) / len(det) if det else None,
        "end_to_end_score": sum(det) / n if n else None,
    }


def bucket(*, rows: int, pages: int, seals: bool | None, domain: str, language: str) -> dict[str, str]:
    return {
        "array_rows": "<=10" if rows <= 10 else "11-50" if rows <= 50 else ">50",
        "table": "continued" if pages > 1 else "single_page",
        "seals": "unknown" if seals is None else "present" if seals else "absent",
        "domain": domain,
        "language": language,
    }
