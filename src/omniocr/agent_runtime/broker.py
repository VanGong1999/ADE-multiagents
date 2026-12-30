"""Tool broker: every effect is authorised per call as the intersection of
plan node tools ∩ pinned agent tools ∩ enabled tool registry ∩ caller provenance ∩ closed argument
schema ∩ the submitter's *current* grants ∩ target scope ∩ approvals ∩ budget.

Only the deterministic coordinator may originate a call. Requests whose provenance is model output or
document content are always denied and recorded, whatever they ask for.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from omniocr.agent_runtime.planner import PlanRevision
from omniocr.agent_runtime.specs import AGENTS, TOOLS
from omniocr.config import active_approval
from omniocr.domain.ids import new_id
from omniocr.identity.service import PERMISSIONS
from omniocr.pipeline.queue import BudgetExceeded, reserve
from omniocr.storage.models import Document, Job, Principal, ToolCall, WorkItem

Origin = Literal["coordinator", "model", "document", "user"]


@dataclass(frozen=True)
class ToolRequest:
    node_id: str
    tool: str
    args: dict[str, Any]
    origin: Origin
    call_key: str
    attempt: int = 1
    tenant_id: str | None = None
    authorization_epoch: int | None = None
    recover_reserved: bool = False


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str
    receipt_only: bool = False


@dataclass(frozen=True)
class ToolResult:
    """FR-28.1: typed outcome of one authorised call. ``elapsed_ms`` stays None when the call was settled
    from its stage outcome rather than timed individually."""

    outcome: Literal["ok", "failed", "skipped", "noop"]
    invocation_id: str | None = None
    evidence_refs: tuple[str, ...] = ()
    artifact_refs: tuple[str, ...] = ()
    reason_code: str | None = None
    retryable: bool = False
    billable_units: int = 0
    elapsed_ms: int | None = None
    truncated: bool = False

    def to_json(self) -> dict[str, Any]:
        return {
            "invocation_id": self.invocation_id,
            "outcome": self.outcome,
            "evidence_refs": list(self.evidence_refs),
            "artifact_refs": list(self.artifact_refs),
            "reason_code": self.reason_code,
            "retryable": self.retryable,
            "billable_units": self.billable_units,
            "elapsed_ms": self.elapsed_ms,
            "truncated": self.truncated,
        }


class ToolDenied(PermissionError):
    def __init__(self, reason: str, *, call_id: str | None = None) -> None:
        super().__init__(reason)
        self.call_id = call_id
        self.reason = reason


def _digest(args: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(args, sort_keys=True, default=str).encode()).hexdigest()


class Broker:
    def __init__(self, plan: PlanRevision) -> None:
        self.plan = plan

    @staticmethod
    def _used_calls(s: Session, job: Job, node_id: str, attempt: int) -> int:
        return (
            s.execute(
                select(func.count())
                .select_from(ToolCall)
                .where(
                    ToolCall.job_id == job.id,
                    ToolCall.node_id == node_id,
                    ToolCall.attempt == attempt,
                    ToolCall.decision == "allow",
                )
            ).scalar()
            or 0
        )

    def remaining_calls(self, s: Session, job: Job, node_id: str, attempt: int) -> int:
        """Scheduling hint for compound operations. Each effect still needs authorization."""
        agent = AGENTS.get(self._agent_of(node_id))
        if agent is None:
            raise ToolDenied("unknown_agent_or_tool")
        return max(0, agent.max_tool_calls - self._used_calls(s, job, node_id, attempt))

    def decide(self, s: Session, job: Job, req: ToolRequest) -> Decision:
        if req.origin != "coordinator":
            return Decision(False, f"origin_{req.origin}_has_no_authority")
        try:
            node = self.plan.node(req.node_id)
        except KeyError:
            return Decision(False, "node_not_in_plan")
        agent = AGENTS.get(node.agent)
        tool = TOOLS.get(req.tool)
        if agent is None or tool is None:
            return Decision(False, "unknown_agent_or_tool")
        if req.tool not in node.tools or req.tool not in agent.allowed_tools:
            return Decision(False, "tool_not_granted_to_node")
        if not tool.enabled:
            return Decision(False, "tool_disabled")
        if tool.requires_approval and active_approval(tool.requires_approval) is None:
            return Decision(False, f"approval_{tool.requires_approval}_missing")
        bad_args = tool.check_args(req.args)
        if bad_args:
            return Decision(False, bad_args)
        if req.tool == "ocr.recognize":
            if req.args["engine"] not in self.plan.engines:
                return Decision(False, "target_out_of_scope")
            if node.node_id != node.stage:
                delta = self.plan.delta_for(node.node_id)
                if not delta or not any(
                    t.page_index == req.args["page"] and t.engine == req.args["engine"]
                    for t in delta.retry_targets
                ):
                    return Decision(False, "target_out_of_scope")
        current = self._current_grants(s, job, req)
        if current:
            return Decision(False, current)
        calls = self._used_calls(s, job, req.node_id, req.attempt)
        if calls >= agent.max_tool_calls:
            return Decision(False, "agent_call_limit_reached")
        if node.node_id != node.stage and req.tool == "ocr.recognize":
            if (calls + 1) * tool.cost_units > node.budget_units:
                return Decision(False, "budget_exhausted")
            prior = s.scalars(
                select(ToolCall).where(
                    ToolCall.job_id == job.id,
                    ToolCall.node_id == node.node_id,
                    ToolCall.args_digest == _digest(req.args),
                    ToolCall.decision == "allow",
                )
            ).all()
            if prior:
                # This grants readback only. A second worker must not inherit
                # authority to send another request, even if the receipt is missing.
                if not (
                    req.recover_reserved
                    and req.attempt == 2
                    and len(prior) == 1
                    and prior[0].attempt == 1
                    and prior[0].tool == req.tool
                    and prior[0].call_key == req.call_key
                    and prior[0].reason == "granted"
                    and s.scalar(
                        select(WorkItem.id).where(
                            WorkItem.job_id == job.id,
                            WorkItem.node_id == node.node_id,
                            WorkItem.attempt == 1,
                            WorkItem.status == "failed",
                            WorkItem.error_code == "LEASE_EXPIRED",
                        )
                    )
                ):
                    return Decision(False, "retry_target_already_reserved")
                return Decision(True, "receipt_only", receipt_only=True)
        return Decision(True, "granted")

    def _current_grants(self, s: Session, job: Job, req: ToolRequest) -> str | None:
        """Re-evaluate the submitter and target at dispatch time; nothing cached from submission counts."""
        return self.access_denial(s, job, req.tenant_id, req.authorization_epoch, req.args.get("page"))

    @staticmethod
    def access_denial(
        s: Session,
        job: Job,
        tenant_id: str | None,
        epoch: int | None,
        page: int | None = None,
        *,
        publishing: bool = False,
    ) -> str | None:
        """Check current read authority before checkpoint restoration and every tool dispatch."""
        if tenant_id is None or tenant_id != job.tenant_id:
            return "tenant_mismatch"
        if epoch is None or epoch != job.authorization_epoch:
            return "authorization_epoch_stale"
        who = select(Principal).where(Principal.tenant_id == job.tenant_id, Principal.id == job.created_by)
        if publishing:
            # Keep the authorization decision ordered with account/role changes until commit.
            who = who.with_for_update(read=True).execution_options(populate_existing=True)
        submitter = s.execute(who).scalar_one_or_none()
        if submitter is None or submitter.disabled:
            return "submitter_disabled"
        roles = set(submitter.roles or [])
        if "admin" not in roles and not (PERMISSIONS["jobs:create"] & roles):
            return "submitter_not_authorized"
        doc = s.execute(
            select(Document).where(Document.tenant_id == job.tenant_id, Document.id == job.document_id)
        ).scalar_one_or_none()
        if doc is None or doc.deleted_at is not None:
            return "document_deleted"
        if isinstance(page, int) and doc.page_count is not None and page >= doc.page_count:
            return "target_out_of_scope"
        return None

    def authorize(self, s: Session, job: Job, req: ToolRequest) -> Decision:
        """Decide, reserve budget, and append to the call ledger in the caller's transaction."""
        decision = self.decide(s, job, req)
        if decision.allowed and not decision.receipt_only:
            tool = TOOLS[req.tool]
            try:
                reserve(s, job, f"tool:{req.call_key}", tool.cost_units)
            except BudgetExceeded:
                decision = Decision(False, "budget_exhausted")
        node_agent = self._agent_of(req.node_id)
        call_id = new_id("tc")
        s.add(
            ToolCall(
                id=call_id,
                tenant_id=job.tenant_id,
                job_id=job.id,
                node_id=req.node_id,
                agent_id=node_agent,
                tool=req.tool,
                decision="allow" if decision.allowed else "deny",
                reason=decision.reason,
                args_digest=_digest(req.args),
                requested_by=req.origin,
                attempt=req.attempt,
                call_key=req.call_key[:200],
            )
        )
        s.flush()
        if not decision.allowed:
            raise ToolDenied(decision.reason, call_id=call_id)
        return decision

    def _agent_of(self, node_id: str) -> str:
        try:
            return self.plan.node(node_id).agent
        except KeyError:
            return "unknown"
