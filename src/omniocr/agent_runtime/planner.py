"""PlanRevision compilation, validation and successor revisions (FR-27.2, FR-38.1, FR-38.2).

Plans express dependencies, joins and budget caps - never authorization; the broker re-checks every
effect. A successor revision only appends validated nodes to a base revision, keeps every earlier node
and the reasons, dedupes on (reason, target, input fingerprint) and allows at most ``MAX_REPLANS``
successors per target. There is no recursive delegation: no registered tool dispatches work."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from typing import Any

from omniocr.agent_runtime.handoffs import schema_digest
from omniocr.agent_runtime.joins import JOIN_KINDS
from omniocr.agent_runtime.specs import AGENTS, STAGE_AGENT, STAGE_SEQUENCE, TOOLS, Effect, registry_digest
from omniocr.engines.base import TRANSIENT

PATTERNS = (
    "deterministic_sequence",
    "scoped_routing",
    "fan_out_join",
    "evaluator_repair",
    "human_escalation",
)
MAX_REPLANS = 2


class InvalidPlan(ValueError):
    pass


@dataclass(frozen=True)
class PlanNode:
    node_id: str
    stage: str
    agent: str
    tools: tuple[str, ...]
    depends_on: tuple[str, ...]
    required: bool
    budget_units: int


@dataclass(frozen=True)
class JoinRule:
    node_id: str
    kind: str
    target_source: str  # where the frozen expected set comes from, e.g. "inspect.pages"
    optional_source: str | None = None


@dataclass(frozen=True, order=True)
class RetryTarget:
    page_index: int
    engine: str
    reason: str


@dataclass(frozen=True)
class Delta:
    """Coordinator delta (FR-38.2): a request to append one successor node."""

    base_plan_revision: int
    triggering_result_id: str
    target_scope: str
    action_type: str  # a registered stage
    input_fingerprint: str
    proposed_budget: int
    reason_code: str
    depends_on: tuple[str, ...] = ()
    retry_targets: tuple[RetryTarget, ...] = ()

    def to_json(self) -> dict[str, Any]:
        data = asdict(self)
        # Preserve existing pinned plan digests, including historical unscoped deltas.
        if not self.retry_targets:
            del data["retry_targets"]
        return data

    @property
    def node_id(self) -> str:
        suffix = self.target_scope
        if len(suffix) > 32:
            suffix = "scope-" + hashlib.sha256(suffix.encode()).hexdigest()[:20]
        return f"{self.action_type}#r{self.base_plan_revision + 1}:{suffix}"

    @property
    def dedupe_key(self) -> tuple[str, str, str]:
        return (self.reason_code, self.target_scope, self.input_fingerprint)


@dataclass(frozen=True)
class PlanRevision:
    job_id: str
    revision: int
    nodes: tuple[PlanNode, ...]
    engines: tuple[str, ...]
    pattern: str = "deterministic_sequence"
    parent_revision: int | None = None
    reason_code: str | None = None
    deadline_at: str | None = None
    join_rules: tuple[JoinRule, ...] = ()
    deltas: tuple[Delta, ...] = ()

    def to_json(self) -> dict[str, object]:
        return {
            "job_id": self.job_id,
            "revision": self.revision,
            "engines": list(self.engines),
            "nodes": [asdict(n) for n in self.nodes],
            "pattern": self.pattern,
            "parent_revision": self.parent_revision,
            "reason_code": self.reason_code,
            "deadline_at": self.deadline_at,
            "join_rules": [asdict(j) for j in self.join_rules],
            "deltas": [d.to_json() for d in self.deltas],
        }

    @property
    def digest(self) -> str:
        return hashlib.sha256(json.dumps(self.to_json(), sort_keys=True).encode()).hexdigest()

    def delta_for(self, node_id: str) -> Delta | None:
        return next((d for d in self.deltas if d.node_id == node_id), None)

    def node(self, node_id: str) -> PlanNode:
        for n in self.nodes:
            if n.node_id == node_id:
                return n
        raise KeyError(node_id)

    @staticmethod
    def from_json(data: dict[str, Any]) -> PlanRevision:
        nodes = tuple(
            PlanNode(**{**n, "tools": tuple(n["tools"]), "depends_on": tuple(n["depends_on"])})
            for n in data["nodes"]
        )
        return PlanRevision(
            str(data["job_id"]),
            int(data["revision"]),
            nodes,
            tuple(data["engines"]),
            str(data.get("pattern", "deterministic_sequence")),
            data.get("parent_revision"),
            data.get("reason_code"),
            data.get("deadline_at"),
            tuple(JoinRule(**j) for j in data.get("join_rules", [])),
            tuple(
                Delta(
                    **{
                        **d,
                        "depends_on": tuple(d.get("depends_on", ())),
                        "retry_targets": tuple(RetryTarget(**t) for t in d.get("retry_targets", ())),
                    }
                )
                for d in data.get("deltas", [])
            ),
        )


DEFAULT_JOINS = (
    JoinRule("reconcile", "all_required", "inspect.pages"),
    JoinRule("reconcile", "independent_evidence", "recognize.page_engines"),
)


OPT_IN_TOOLS = frozenset({"egress.deepseek", "page.render_roi"})


def compile_default_plan(
    job_id: str,
    engines: list[str],
    page_budget: int,
    deadline_at: str | None = None,
    opt_in: frozenset[str] = frozenset(),
    *,
    page_pairs: bool = False,
) -> PlanRevision:
    """``opt_in`` names restricted tools this job asked for; they are granted only to nodes whose agent
    allows them, and every call is still checked by the broker and the egress policy."""
    if opt_in - OPT_IN_TOOLS:
        raise InvalidPlan(f"unknown opt-in tools {sorted(opt_in - OPT_IN_TOOLS)}")
    nodes: list[PlanNode] = []
    prev: str | None = None
    for stage in STAGE_SEQUENCE:
        agent = AGENTS[STAGE_AGENT[stage]]
        tools = tuple(sorted(t for t in agent.allowed_tools if t not in OPT_IN_TOOLS or t in opt_in))
        per_call = sum(TOOLS[t].cost_units for t in tools)
        budget = (
            per_call
            * (page_budget if stage in ("render", "recognize") else 1)
            * (2 * page_budget if stage == "repair" else 1)
            * (max(1, len(engines)) if stage == "recognize" else 1)
        )
        nodes.append(PlanNode(stage, stage, agent.ref, tools, (prev,) if prev else (), True, budget))
        prev = stage
    plan = PlanRevision(
        job_id,
        1,
        tuple(nodes),
        tuple(engines),
        pattern="fan_out_join" if page_pairs else "deterministic_sequence",
        deadline_at=deadline_at,
        join_rules=DEFAULT_JOINS,
    )
    validate_plan(plan)
    return plan


def compile_split_plan(job_id: str, fingerprint: str, count: int) -> PlanRevision:
    """No recognition, repair or network tools on a pinned document revision."""
    nodes: list[PlanNode] = []
    for stage, tools in (
        ("extract", ("extract.fields",)),
        ("verify", ("ir.verify",)),
        ("finalize", ("review.open", "revision.commit")),
    ):
        cap = sum(TOOLS[t].cost_units for t in tools) * (count if stage == "extract" else 1)
        deps = (nodes[-1].stage,) if nodes else ()
        nodes.append(PlanNode(stage, stage, STAGE_AGENT[stage], tools, deps, True, cap))
    plan = PlanRevision(job_id, 1, tuple(nodes), (), reason_code="split:" + fingerprint)
    validate_plan(plan)
    return plan


def validate_plan(plan: PlanRevision, budget_units: int | None = None) -> None:
    ids = [n.node_id for n in plan.nodes]
    if len(set(ids)) != len(ids):
        raise InvalidPlan("duplicate node ids")
    known = set(ids)
    for n in plan.nodes:
        agent = AGENTS.get(n.agent)
        if agent is None:
            raise InvalidPlan(f"{n.node_id}: unpinned or unknown agent {n.agent}")
        if agent.stage != n.stage:
            raise InvalidPlan(f"{n.node_id}: agent {n.agent} is not registered for stage {n.stage}")
        for t in n.tools:
            if t not in TOOLS or t not in agent.allowed_tools:
                raise InvalidPlan(f"{n.node_id}: tool {t} not allowed for {n.agent}")
        for d in n.depends_on:
            if d not in known:
                raise InvalidPlan(f"{n.node_id}: unknown dependency {d}")
    # Kahn's algorithm for cycle detection.
    indeg = {n.node_id: len(n.depends_on) for n in plan.nodes}
    children: dict[str, list[str]] = {i: [] for i in ids}
    for n in plan.nodes:
        for d in n.depends_on:
            children[d].append(n.node_id)
    queue = [i for i, d in indeg.items() if d == 0]
    seen = 0
    while queue:
        cur = queue.pop()
        seen += 1
        for c in children[cur]:
            indeg[c] -= 1
            if indeg[c] == 0:
                queue.append(c)
    if seen != len(ids):
        raise InvalidPlan("plan contains a cycle")
    if budget_units is not None and sum(n.budget_units for n in plan.nodes) > budget_units:
        raise InvalidPlan("plan budget exceeds job budget")
    if plan.pattern == "fan_out_join" and (
        len(plan.engines) != 1 or plan.engines[0] not in {"E09", "E10", "FIXTURE"}
    ):
        raise InvalidPlan("page fan-out requires one local engine")
    if plan.pattern not in PATTERNS:
        raise InvalidPlan(f"unknown orchestration pattern {plan.pattern}")
    committers = [n.node_id for n in plan.nodes if any(TOOLS[t].effect is Effect.COMMIT for t in n.tools)]
    if len(committers) > 1:
        raise InvalidPlan(f"more than one committing node: {committers}")
    for j in plan.join_rules:
        if j.node_id not in known:
            raise InvalidPlan(f"join on unknown node {j.node_id}")
        if j.kind not in JOIN_KINDS:
            raise InvalidPlan(f"unknown join kind {j.kind}")
    if plan.parent_revision is not None and plan.parent_revision != plan.revision - 1:
        raise InvalidPlan("successor must extend the immediately preceding revision")


def append_successor(plan: PlanRevision, delta: Delta, budget_units: int | None = None) -> PlanRevision:
    """Append one validated successor node; earlier nodes, deltas and revisions stay unchanged."""
    if delta.base_plan_revision != plan.revision:
        raise InvalidPlan(
            f"STALE_BASE: delta targets revision {delta.base_plan_revision}, plan is {plan.revision}"
        )
    if any(d.dedupe_key == delta.dedupe_key for d in plan.deltas):
        raise InvalidPlan("DUPLICATE_DELTA")
    if sum(1 for d in plan.deltas if d.target_scope == delta.target_scope) >= MAX_REPLANS:
        raise InvalidPlan(f"REPLAN_LIMIT: {delta.target_scope} already replanned {MAX_REPLANS} times")
    agent_ref = STAGE_AGENT.get(delta.action_type)
    if agent_ref is None:
        raise InvalidPlan(f"unregistered action {delta.action_type}")
    agent = AGENTS[agent_ref]
    if delta.proposed_budget <= 0 or delta.proposed_budget > agent.max_tool_calls * 3:
        raise InvalidPlan("proposed budget outside the agent cap")
    if delta.action_type == "recognize":
        targets = delta.retry_targets
        pairs = {(t.page_index, t.engine) for t in targets}
        if (
            not targets
            or len(pairs) != len(targets)
            or delta.depends_on != ("recognize",)
            or delta.reason_code != "PAGE_UNRECOGNIZED_TRANSIENT"
            or any(
                type(t.page_index) is not int
                or t.page_index < 0
                or t.engine not in plan.engines
                or t.reason not in {code.value for code in TRANSIENT}
                for t in targets
            )
            or delta.target_scope != "pages:" + ",".join(map(str, sorted({t.page_index for t in targets})))
            or delta.proposed_budget != len(targets) * TOOLS["ocr.recognize"].cost_units
        ):
            raise InvalidPlan("invalid OCR retry targets")
    elif delta.retry_targets:
        raise InvalidPlan("unexpected OCR retry targets")
    node = PlanNode(
        delta.node_id,
        delta.action_type,
        agent.ref,
        tuple(
            sorted(
                t
                for t in agent.allowed_tools
                if t not in OPT_IN_TOOLS or any(t in n.tools for n in plan.nodes)
            )
        ),
        delta.depends_on,
        False,
        delta.proposed_budget,
    )
    nxt = PlanRevision(
        plan.job_id,
        plan.revision + 1,
        (*plan.nodes, node),
        plan.engines,
        plan.pattern,
        plan.revision,
        delta.reason_code,
        plan.deadline_at,
        plan.join_rules,
        (*plan.deltas, delta),
    )
    validate_plan(nxt, budget_units)
    return nxt


def config_snapshot(profile: Any, workspace_policy: dict[str, Any] | None = None) -> dict[str, Any]:
    """FR-25.2: the configuration a job runs under is frozen at intake; later edits affect new jobs only.
    A workspace policy can only lower profile limits (FR-22.3)."""
    limits = profile.limits.model_dump(mode="json")
    body: dict[str, Any] = {"profile": profile.name, "limits": limits}
    if workspace_policy is not None:
        limits["max_pages"] = min(limits["max_pages"], int(workspace_policy["max_pages_per_job"]))
        body["workspace_policy"] = workspace_policy
    digest = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
    return {**body, "digest": digest}


def work_envelope(
    plan: PlanRevision,
    node: PlanNode,
    options: dict[str, Any],
    job: Any,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """FR-27.3 work envelope pinned at enqueue; workers never widen it."""
    return {
        "config_snapshot": config,
        "options": options,
        "agent": node.agent,
        "plan_node_id": node.node_id,
        "plan_digest": plan.digest,
        "agent_spec_version": AGENTS[node.agent].fingerprint(),
        "tool_registry_digest": registry_digest(),
        "port_schema_digest": schema_digest(),
        "skill_refs": [],
        "memory_snapshot_id": None,
        "authorization_epoch": int(job.authorization_epoch or 1),
    }
