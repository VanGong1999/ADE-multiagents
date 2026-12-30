"""Explain a failed required stage only when the broker and the fenced failure agree."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from omniocr.agent_runtime.specs import STAGE_AGENT
from omniocr.storage.models import Job, ToolCall, WorkItem

# Only these public categories can be sent to a jobs:read viewer. Never pass through
# a tool name, request, event payload, raw error or principal identifier.
_CATEGORIES = {
    "agent_call_limit_reached": "call_limit",
    "budget_exhausted": "cost_limit",
    "authorization_epoch_stale": "grant_changed",
    "submitter_disabled": "grant_changed",
    "submitter_not_authorized": "grant_changed",
    "target_out_of_scope": "target_scope",
    "tool_disabled": "tool_unavailable",
    "tool_not_granted_to_node": "tool_unavailable",
    "unknown_agent_or_tool": "tool_unavailable",
    "args_schema_violation": "invalid_parameters",
    "retry_target_already_reserved": "duplicate_retry",
    "approval_A4_missing": "approval_required",
    "approval_A8_missing": "approval_required",
}


def verified_stops(s: Session, jobs: Iterable[Job]) -> dict[str, dict[str, Any]]:
    """One bounded page of authorized jobs. Historical failures require an unambiguous match."""
    failed = {
        j.id: j.error_code
        for j in jobs
        if j.status == "failed" and j.error_code in ("POLICY_DENIED", "BUDGET_EXHAUSTED")
    }
    if not failed:
        return {}
    stmt = (
        select(WorkItem, ToolCall.id, ToolCall.agent_id, ToolCall.reason)
        .outerjoin(
            ToolCall,
            and_(
                ToolCall.job_id == WorkItem.job_id,
                ToolCall.tenant_id == WorkItem.tenant_id,
                ToolCall.node_id == WorkItem.node_id,
                ToolCall.attempt == WorkItem.attempt,
                ToolCall.decision == "deny",
                ToolCall.requested_by == "coordinator",
            ),
        )
        .where(
            WorkItem.job_id.in_(failed),
            WorkItem.status == "failed",
            WorkItem.error_code.in_(set(failed.values())),
        )
    )
    matches: dict[str, list[dict[str, Any] | None]] = {}
    for item, call_id, agent, reason in s.execute(stmt):
        if failed[item.job_id] != item.error_code or (item.payload or {}).get("required") is False:
            continue
        result = item.result if isinstance(item.result, dict) else {}
        pinned = result.get("denied_call_id")
        if "denied_call_id" in result and pinned != call_id:
            continue
        category = _CATEGORIES.get(reason)
        candidates = matches.setdefault(item.job_id, [])
        if (
            not call_id
            or not category
            or result.get("error") != reason
            or STAGE_AGENT.get(item.stage) != agent
            or (item.error_code == "BUDGET_EXHAUSTED" and category not in ("cost_limit", "call_limit"))
        ):
            candidates.append(None)
            continue
        summary: dict[str, Any] = {
            "stop_detail": {"stage": item.stage, "attempt": item.attempt, "category": category}
        }
        if category in ("call_limit", "cost_limit"):
            summary["stop_reason"] = "budget"
        candidates.append(summary)
    return {key: rows[0] for key, rows in matches.items() if len(rows) == 1 and rows[0] is not None}
