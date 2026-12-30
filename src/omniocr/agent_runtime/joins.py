"""Deterministic joins over frozen expected targets (FR-38.3).

The expected set (required/optional targets, input digests, deadline) is frozen from the plan and the
committed upstream manifest before any branch result is read; the number of results that actually arrive
never redefines it. Branch results are validated (committed, scope, lease, known target, on time), then
merged in a stable order, so the report depends only on the set of accepted events and their timing -
never on arrival order. Late results are kept as diagnostics and cannot change a closed join."""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any, Literal

JoinKind = Literal["all_required", "independent_evidence", "structural_continuation", "optional_enrichment"]
JOIN_KINDS: tuple[str, ...] = (
    "all_required",
    "independent_evidence",
    "structural_continuation",
    "optional_enrichment",
)
Status = Literal["ok", "blank", "not_applicable", "candidate", "failed", "timeout", "revoked"]
USABLE: frozenset[str] = frozenset({"ok", "blank", "not_applicable"})


@dataclass(frozen=True)
class JoinSpec:
    plan_revision: int
    join_kind: JoinKind
    required_targets: tuple[str, ...]
    optional_targets: tuple[str, ...] = ()
    input_digests: tuple[tuple[str, str], ...] = ()
    deadline_at: float | None = None

    def __post_init__(self) -> None:
        if self.join_kind not in JOIN_KINDS:
            raise ValueError(f"unknown join kind {self.join_kind}")
        if self.deadline_at is not None and not math.isfinite(self.deadline_at):
            raise ValueError("invalid join deadline")
        targets = set(self.required_targets) | set(self.optional_targets)
        if len(dict(self.input_digests)) != len(self.input_digests) or any(
            key not in targets or not digest.strip() for key, digest in self.input_digests
        ):
            raise ValueError("invalid input digest binding")
        both = set(self.required_targets) & set(self.optional_targets)
        if both:
            raise ValueError(f"targets both required and optional: {sorted(both)}")
        if len(set(self.required_targets)) != len(self.required_targets):
            raise ValueError("duplicate required targets")
        if len(set(self.optional_targets)) != len(self.optional_targets):
            raise ValueError("duplicate optional targets")

    def to_json(self) -> dict[str, Any]:
        return {
            "plan_revision": self.plan_revision,
            "join_kind": self.join_kind,
            "required_targets": list(self.required_targets),
            "optional_targets": list(self.optional_targets),
            "input_digests": dict(self.input_digests),
            "deadline_at": self.deadline_at,
        }


@dataclass(frozen=True)
class BranchResult:
    result_id: str
    target: str
    status: Status
    at: float
    committed: bool = True
    scope_ok: bool = True
    lease_ok: bool = True
    lineage: str | None = None
    value: str | None = None
    input_digest: str | None = None
    order: tuple[int, int] = (0, 0)  # (physical page, reading order)


@dataclass
class JoinReport:
    spec: JoinSpec
    accepted: list[str] = field(default_factory=list)
    rejected: list[tuple[str, str]] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    uncertain: list[tuple[str, str]] = field(default_factory=list)
    duplicate: list[str] = field(default_factory=list)
    late: list[str] = field(default_factory=list)
    used_lineages: dict[str, list[str]] = field(default_factory=dict)
    outcome: str = "complete"

    def to_json(self) -> dict[str, Any]:
        return {
            **self.spec.to_json(),
            "accepted": self.accepted,
            "rejected": [{"result_id": r, "reason": why} for r, why in self.rejected],
            "missing": self.missing,
            "uncertain": [{"target": t, "reason": why} for t, why in self.uncertain],
            "duplicate": self.duplicate,
            "late": self.late,
            "used_lineages": self.used_lineages,
            "outcome": self.outcome,
        }


def _key(r: BranchResult) -> tuple[Any, ...]:
    return (r.order, r.target, r.lineage or "", r.result_id)


def _validate(targets: set[str], digests: dict[str, str], r: BranchResult) -> str | None:
    if not r.committed:
        return "uncommitted"
    if not r.scope_ok:
        return "scope_mismatch"
    if not r.lease_ok:
        return "stale_lease"
    if r.target not in targets:
        return "unexpected_target"
    expected = digests.get(r.target)
    if expected is not None and r.input_digest != expected:
        return "input_digest_mismatch"
    return None


def settle(spec: JoinSpec, results: Iterable[BranchResult]) -> JoinReport:
    rep = JoinReport(spec)
    targets = set(spec.required_targets) | set(spec.optional_targets)
    digests = dict(spec.input_digests)
    valid: dict[str, BranchResult] = {}
    conflicts: set[str] = set()
    for r in sorted(results, key=_key):
        if not math.isfinite(r.at):
            rep.rejected.append((r.result_id, "invalid_timestamp"))
            continue
        if spec.deadline_at is not None and r.at > spec.deadline_at:
            rep.late.append(r.result_id)
            continue
        why = _validate(targets, digests, r)
        if why is not None:
            rep.rejected.append((r.result_id, why))
        elif not r.result_id.strip():
            rep.rejected.append((r.result_id, "missing_result_id"))
        elif valid.setdefault(r.result_id, r) != r:
            conflicts.add(r.result_id)
    for rid in conflicts:
        del valid[rid]
        rep.rejected.append((rid, "result_id_conflict"))
    by_target: dict[str, list[BranchResult]] = {}
    for r in valid.values():
        by_target.setdefault(r.target, []).append(r)
    {
        "all_required": _all_required,
        "independent_evidence": _independent,
        "structural_continuation": _structural,
        "optional_enrichment": _optional,
    }[spec.join_kind](spec, by_target, rep)
    rep.accepted.sort()
    rep.missing.sort()
    rep.uncertain.sort()
    rep.duplicate.sort()
    rep.late.sort()
    rep.rejected.sort()
    return rep


def _first_usable(rs: list[BranchResult], rep: JoinReport) -> BranchResult | None:
    usable = [r for r in rs if r.status in USABLE]
    for extra in usable[1:]:
        rep.duplicate.append(extra.result_id)
    return usable[0] if usable else None


def _all_required(spec: JoinSpec, by: dict[str, list[BranchResult]], rep: JoinReport) -> None:
    for t in spec.required_targets:
        hit = _first_usable(by.get(t, []), rep)
        if hit is None:
            rep.missing.append(t)
        else:
            rep.accepted.append(t)
    for t in spec.optional_targets:
        hit = _first_usable(by.get(t, []), rep)
        if hit is None:
            rep.uncertain.append((t, "optional_missing"))
        else:
            rep.accepted.append(t)
    required_ok = set(rep.accepted).intersection(spec.required_targets)
    if not rep.missing:
        rep.outcome = "complete"
    else:
        rep.outcome = "partial" if required_ok else "failed"


def _independent(spec: JoinSpec, by: dict[str, list[BranchResult]], rep: JoinReport) -> None:
    conflict = False
    required = set(spec.required_targets)
    for t in (*spec.required_targets, *spec.optional_targets):
        votes: dict[str, BranchResult] = {}
        values: set[str] = set()
        unavailable = False
        for r in by.get(t, []):
            # A blank page can satisfy a physical-page join, but cannot
            # supply a text vote, even if an upstream adapter left a value.
            if r.status != "ok":
                if r.status in USABLE:
                    unavailable = True
                continue
            lineage = (r.lineage or "").strip()
            if not lineage:
                rep.duplicate.append(r.result_id)  # unknown lineage never counts as a vote
                continue
            if r.value is None or not r.value.strip():
                unavailable = True
                continue
            # A duplicate never adds a vote, but its disagreement still matters.
            values.add(r.value)
            if lineage in votes:
                rep.duplicate.append(r.result_id)  # same lineage repeated is one vote
                continue
            votes[lineage] = r
        rep.used_lineages[t] = sorted(votes)
        if not votes:
            if unavailable:
                rep.uncertain.append((t, "no_comparable_text"))
            if t in required:
                rep.missing.append(t)
            elif not unavailable:
                rep.uncertain.append((t, "optional_missing"))
        elif len(values) > 1:
            rep.uncertain.append((t, "conflict"))
            conflict = True
        elif len(votes) < 2:
            rep.uncertain.append((t, "single_lineage"))
        else:
            rep.accepted.append(t)
    rep.outcome = "review" if conflict or required.difference(rep.accepted) else "complete"


def _structural(spec: JoinSpec, by: dict[str, list[BranchResult]], rep: JoinReport) -> None:
    for t in (*spec.required_targets, *spec.optional_targets):
        rs = by.get(t, [])
        hit = _first_usable(rs, rep)
        if hit is not None:
            rep.accepted.append(t)
        elif any(r.status == "candidate" for r in rs):
            rep.uncertain.append((t, "candidate"))
        else:
            rep.uncertain.append((t, "unresolved"))
    rep.outcome = "complete" if not rep.uncertain else "unresolved"


def _optional(spec: JoinSpec, by: dict[str, list[BranchResult]], rep: JoinReport) -> None:
    _all_required(spec, by, rep)
    if rep.outcome == "complete" and any(why == "optional_missing" for _, why in rep.uncertain):
        rep.outcome = "degraded"
