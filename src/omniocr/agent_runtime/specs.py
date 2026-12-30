"""Pinned agent and tool specifications. Read-only at runtime; content can never extend them."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import Any


class Effect(StrEnum):
    READ = "read"
    COMPUTE = "compute"
    WRITE_CANDIDATE = "write_candidate"
    COMMIT = "commit"
    EGRESS = "egress"


ArgType = type[int] | type[str]


@dataclass(frozen=True)
class ArgSpec:
    type: ArgType
    min: int | None = None
    max: int | None = None
    max_len: int = 64


@dataclass(frozen=True)
class ToolSpec:
    name: str
    version: str
    effect: Effect
    cost_units: int
    enabled: bool = True
    requires_approval: str | None = None
    input_schema: MappingProxyType[str, ArgSpec] = field(default_factory=lambda: MappingProxyType({}))
    description: str = ""
    timeout_s: float = 120.0
    idempotency_mode: str = "call_key"
    retry_class: str = "node"
    response_max_bytes: int = 64 * 1024 * 1024
    implementation_ref: str = ""

    def check_args(self, args: dict[str, Any]) -> str | None:
        """Closed schema: unknown keys, missing keys, wrong types and out-of-range values all fail."""
        if set(args) != set(self.input_schema):
            return "args_schema_violation"
        for key, spec in self.input_schema.items():
            v = args[key]
            if spec.type is int:
                if not isinstance(v, int) or isinstance(v, bool):
                    return "args_schema_violation"
                if (spec.min is not None and v < spec.min) or (spec.max is not None and v > spec.max):
                    return "args_schema_violation"
            elif not isinstance(v, str) or not v or len(v) > spec.max_len:
                return "args_schema_violation"
        return None

    def fingerprint(self) -> str:
        body = {
            "name": self.name,
            "version": self.version,
            "effect": self.effect.value,
            "cost": self.cost_units,
            "approval": self.requires_approval,
            "schema": {k: [v.type.__name__, v.min, v.max, v.max_len] for k, v in self.input_schema.items()},
            "impl": self.implementation_ref,
        }
        return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


@dataclass(frozen=True)
class AgentSpec:
    agent_id: str
    version: str
    stage: str
    allowed_tools: frozenset[str]
    max_tool_calls: int
    context_kinds: frozenset[str] = field(default_factory=frozenset)
    input_ports: tuple[str, ...] = ()
    output_port: str = ""
    exit_condition: str = "port_valid"

    @property
    def ref(self) -> str:
        return f"{self.agent_id}@{self.version}"

    def fingerprint(self) -> str:
        body = {
            "ref": self.ref,
            "stage": self.stage,
            "tools": sorted(TOOLS[t].fingerprint() for t in self.allowed_tools),
            "max_calls": self.max_tool_calls,
            "context": sorted(self.context_kinds),
            "in": list(self.input_ports),
            "out": self.output_port,
            "exit": self.exit_condition,
        }
        return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


def _schema(**kw: ArgSpec) -> MappingProxyType[str, ArgSpec]:
    return MappingProxyType(kw)


PAGE = ArgSpec(int, min=0, max=100_000)
_IMPL = "omniocr.pipeline.runner.Runner.stage_"
MAX_EXTRACT_CALLS = 64  # one per remote chunk call plus the stage grant; the engine caps chunks below this

TOOLS: MappingProxyType[str, ToolSpec] = MappingProxyType(
    {
        t.name: t
        for t in [
            ToolSpec("pdf.inspect", "1", Effect.READ, 1, implementation_ref=_IMPL + "inspect"),
            ToolSpec(
                "page.render",
                "1",
                Effect.COMPUTE,
                2,
                input_schema=_schema(page=PAGE, dpi=ArgSpec(int, min=72, max=600)),
                implementation_ref=_IMPL + "render",
            ),
            ToolSpec(
                "ocr.recognize",
                "1",
                Effect.WRITE_CANDIDATE,
                5,
                input_schema=_schema(page=PAGE, engine=ArgSpec(str, max_len=40)),
                implementation_ref=_IMPL + "recognize",
            ),
            ToolSpec(
                "page.render_roi",
                "1",
                Effect.COMPUTE,
                2,
                input_schema=_schema(
                    page=PAGE,
                    dpi=ArgSpec(int, min=400, max=400),
                    left=PAGE,
                    top=PAGE,
                    right=PAGE,
                    bottom=PAGE,
                ),
                implementation_ref="omniocr.pipeline.runner.Runner._original_crop",
            ),
            ToolSpec("ir.reconcile", "1", Effect.COMPUTE, 1, implementation_ref=_IMPL + "reconcile"),
            ToolSpec("ir.ground", "1", Effect.COMPUTE, 1, implementation_ref=_IMPL + "ground"),
            ToolSpec("extract.fields", "1", Effect.COMPUTE, 1, implementation_ref=_IMPL + "extract"),
            ToolSpec("ir.verify", "1", Effect.COMPUTE, 1, implementation_ref=_IMPL + "verify"),
            ToolSpec("repair.diagnose", "1", Effect.COMPUTE, 1, implementation_ref=_IMPL + "repair"),
            ToolSpec(
                "ocr.recognize_roi",
                "1",
                Effect.WRITE_CANDIDATE,
                3,
                input_schema=_schema(
                    page=PAGE,
                    engine=ArgSpec(str, max_len=40),
                    action=ArgSpec(str, max_len=40),
                    round=ArgSpec(int, min=1, max=2),
                ),
                implementation_ref=_IMPL + "repair",
            ),
            ToolSpec("revision.commit", "1", Effect.COMMIT, 1, implementation_ref=_IMPL + "finalize"),
            ToolSpec("review.open", "1", Effect.COMMIT, 0, implementation_ref=_IMPL + "finalize"),
            ToolSpec(
                "egress.deepseek",
                "1",
                Effect.EGRESS,
                10,
                requires_approval="A4",
                implementation_ref="omniocr.egress.gateway.EgressGateway.call",
            ),
            ToolSpec("net.fetch", "1", Effect.EGRESS, 1, enabled=False, requires_approval="A8"),
        ]
    }
)

AGENTS: MappingProxyType[str, AgentSpec] = MappingProxyType(
    {
        a.ref: a
        for a in [
            AgentSpec(
                "inspector",
                "1",
                "inspect",
                frozenset({"pdf.inspect"}),
                1,
                frozenset({"source"}),
                (),
                "inspect",
            ),
            AgentSpec(
                "renderer",
                "1",
                "render",
                frozenset({"page.render"}),
                400,
                frozenset({"source"}),
                ("inspect",),
                "render",
            ),
            AgentSpec(
                "recognizer",
                "2",
                "recognize",
                frozenset({"ocr.recognize"}),
                400,
                frozenset({"render", "text_layer", "engine_result"}),
                ("inspect", "render"),
                "recognize",
            ),
            AgentSpec(
                "reconciler",
                "1",
                "reconcile",
                frozenset({"ir.reconcile"}),
                1,
                frozenset({"candidates", "sidecar"}),
                ("inspect", "render", "recognize"),
                "reconcile",
            ),
            AgentSpec(
                "grounder",
                "1",
                "ground",
                frozenset({"ir.ground"}),
                1,
                frozenset({"draft_ir"}),
                ("render", "reconcile"),
                "ground",
            ),
            AgentSpec(
                "extractor",
                "1",
                "extract",
                frozenset({"extract.fields"}),
                1,
                frozenset({"draft_ir", "extraction_reply"}),
                ("render", "reconcile"),
                "extract",
            ),
            AgentSpec(
                "extractor",
                "2",
                "extract",
                frozenset({"extract.fields", "egress.deepseek"}),
                MAX_EXTRACT_CALLS,
                frozenset({"draft_ir", "extraction_reply"}),
                ("render", "reconcile"),
                "extract",
            ),
            AgentSpec(
                "verifier",
                "1",
                "verify",
                frozenset({"ir.verify"}),
                1,
                frozenset({"draft_ir", "fields", "sidecar", "text_layer"}),
                ("inspect", "render", "recognize", "reconcile", "ground", "extract"),
                "verify",
            ),
            AgentSpec(
                "repairer",
                "2",
                "repair",
                frozenset({"repair.diagnose", "ocr.recognize_roi", "page.render_roi"}),
                200,
                frozenset(
                    {
                        "draft_ir",
                        "render",
                        "fields",
                        "verification",
                        "sidecar",
                        "text_layer",
                        "engine_result",
                        "source",
                    }
                ),
                ("inspect", "render", "recognize", "reconcile", "extract", "verify"),
                "repair",
            ),
            AgentSpec(
                "finalizer",
                "1",
                "finalize",
                frozenset({"revision.commit", "review.open"}),
                2,
                frozenset({"draft_ir", "fields", "verification"}),
                ("inspect", "render", "recognize", "reconcile", "extract", "verify", "repair"),
                "finalize",
            ),
        ]
    }
)

STAGE_SEQUENCE = [
    "inspect",
    "render",
    "recognize",
    "reconcile",
    "ground",
    "extract",
    "verify",
    "repair",
    "finalize",
]
STAGE_AGENT = {a.stage: a.ref for a in AGENTS.values()}


def committers() -> list[str]:
    return sorted(
        a.ref for a in AGENTS.values() if any(TOOLS[t].effect is Effect.COMMIT for t in a.allowed_tools)
    )


def registry_digest() -> str:
    body = sorted(t.fingerprint() for t in TOOLS.values())
    return hashlib.sha256(json.dumps(body).encode()).hexdigest()


def check_registry() -> None:
    """Invariants checked at import: one committer, every agent tool registered, ports declared."""
    if committers() != [STAGE_AGENT["finalize"]]:
        raise RuntimeError(f"exactly one committer required, got {committers()}")
    for a in AGENTS.values():
        missing = a.allowed_tools - set(TOOLS)
        if missing:
            raise RuntimeError(f"{a.ref} grants unregistered tools {sorted(missing)}")
        if a.output_port != a.stage:
            raise RuntimeError(f"{a.ref} output port {a.output_port!r} != stage")
        for port in a.input_ports:
            if STAGE_SEQUENCE.index(port) >= STAGE_SEQUENCE.index(a.stage):
                raise RuntimeError(f"{a.ref} consumes non-upstream port {port}")


check_registry()
