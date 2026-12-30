"""Closed set of stop reasons (FR-38.6).

Every way the runtime stops work early - a job, a node, a branch or a repair loop - maps to exactly one
of these reasons, so loops, duplicates, lack of improvement, budget, unknown delivery, leases,
authorization and recovery drift are never folded into a generic failure. Codes that are input
rejections (bad media, corrupt PDF) are not stops and classify to ``None``.
"""

from __future__ import annotations

from typing import Literal

StopReason = Literal[
    "loop",
    "duplicate",
    "no_improvement",
    "no_progress",
    "budget",
    "deadline",
    "concurrency",
    "unknown_delivery",
    "lease",
    "authorization",
    "recovery_mismatch",
    "cancelled",
]

STOP_REASONS: tuple[StopReason, ...] = (
    "loop",
    "duplicate",
    "no_improvement",
    "no_progress",
    "budget",
    "deadline",
    "concurrency",
    "unknown_delivery",
    "lease",
    "authorization",
    "recovery_mismatch",
    "cancelled",
)

_CODES: dict[str, StopReason] = {
    "REPLAN_LIMIT": "loop",
    "DUPLICATE_DELTA": "duplicate",
    "duplicate_fingerprint": "duplicate",
    "roi_rounds_exhausted": "loop",
    "no_improvement": "no_improvement",
    "NO_PROGRESS": "no_progress",
    "BUDGET_EXHAUSTED": "budget",
    "budget_exhausted": "budget",
    "page_budget_exhausted": "budget",
    "job_budget_exhausted": "budget",
    "agent_call_limit_reached": "budget",
    "CONTEXT_BUDGET_EXHAUSTED": "budget",
    "CONTEXT_REQUIRED_UNIT_TOO_LARGE": "budget",
    "JOB_DEADLINE_EXCEEDED": "deadline",
    "deadline": "deadline",
    "TENANT_QUOTA_EXCEEDED": "concurrency",
    "UNKNOWN_DELIVERY": "unknown_delivery",
    "unknown_delivery_pending": "unknown_delivery",
    "LEASE_EXPIRED": "lease",
    "STALE_LEASE": "lease",
    "stale_lease": "lease",
    "POLICY_DENIED": "authorization",
    "CONTEXT_ACCESS_DENIED": "authorization",
    "authorization_epoch_stale": "authorization",
    "submitter_disabled": "authorization",
    "submitter_not_authorized": "authorization",
    "DOCUMENT_DELETED": "authorization",
    "document_deleted": "authorization",
    "EVIDENCE_NO_LONGER_ACCESSIBLE": "authorization",
    "AGENT_SPEC_DRIFT": "recovery_mismatch",
    "INVALID_PLAN": "recovery_mismatch",
    "INVALID_HANDOFF": "recovery_mismatch",
    "STALE_BASE": "recovery_mismatch",
    "input_digest_mismatch": "recovery_mismatch",
    "scope_mismatch": "recovery_mismatch",
    "EVIDENCE_DIGEST_MISMATCH": "recovery_mismatch",
    "CANCELLED": "cancelled",
}


def stop_reason(code: str | None) -> StopReason | None:
    """Classify a machine code; detail after ``:`` (ids) is ignored."""
    if not code:
        return None
    return _CODES.get(code.split(":", 1)[0])
