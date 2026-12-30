"""ContextManifest (FR-37.1) and working memory (FR-29.1).

The manifest separates what a node was *authorised* to read from what was *selected*, actually
*materialised*, and *omitted*. Every item carries an authority class; anything derived from a document
(source bytes, renders, OCR candidates, IR, extracted fields) is ``untrusted_document`` and can never be
placed in the ``control``, ``policy`` or ``credential`` layers, whatever its text says.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, BinaryIO, Literal

from sqlalchemy.orm import Session

from omniocr.agent_runtime.specs import AGENTS, registry_digest
from omniocr.domain.ids import new_id
from omniocr.storage.models import ContextManifestRow, Job

CONTEXT_BUILDER_VERSION = "ctx-4"

AuthorityClass = Literal["control", "policy", "credential", "evidence", "untrusted_document", "task_data"]
DOCUMENT_DERIVED = frozenset(
    {
        "source",
        "render",
        "text_layer",
        "candidates",
        "draft_ir",
        "fields",
        "verification",
        "sidecar",
        "handoff",
        "engine_result",
        "extraction_reply",
    }
)
PRIVILEGED = frozenset({"control", "policy", "credential"})


class ContextViolation(PermissionError):
    def __init__(self, code: str, detail: str) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code


@dataclass(frozen=True)
class ContextRef:
    kind: str
    ref_id: str
    sha256: str | None = None
    size: int | None = None
    authority_class: AuthorityClass | None = None

    def permits(self, actual: ContextRef) -> bool:
        return (
            (self.kind, self.ref_id, self.authority()) == (actual.kind, actual.ref_id, actual.authority())
            and (self.sha256 is None or self.sha256 == actual.sha256)
            and (self.size is None or self.size == actual.size)
        )

    def authority(self) -> AuthorityClass:
        if self.authority_class is not None:
            return self.authority_class
        return "untrusted_document" if self.kind in DOCUMENT_DERIVED else "task_data"


@dataclass
class ContextManifest:
    node_id: str
    agent: str
    attempt_id: int | None = None
    tenant_id: str | None = None
    workspace_id: str | None = None
    schema_digest: str | None = None
    budget_limits: dict[str, int | None] = field(default_factory=dict)
    authorized: list[ContextRef] = field(default_factory=list)
    selected: list[ContextRef] = field(default_factory=list)
    materialized: list[ContextRef] = field(default_factory=list)
    omitted: list[tuple[ContextRef, str]] = field(default_factory=list)
    working_memory: WorkingMemory | None = None
    skill_digests: list[str] = field(default_factory=list)  # pinned skill bodies used (FR-30.2)
    memory_entry_ids: list[str] = field(default_factory=list)  # approved memory applied (FR-29.3)
    assembly: dict[str, Any] | None = None  # FR-37.2 deterministic assembly and wire receipt
    checkpoint: dict[str, Any] | None = None  # FR-37.4 reversible working-set checkpoint
    resume: dict[str, Any] | None = None  # FR-37.4 rehydration of the previous attempt's checkpoint

    def authorize(self, ref: ContextRef) -> None:
        spec = AGENTS[self.agent]
        if ref.kind in DOCUMENT_DERIVED and ref.authority() in PRIVILEGED:
            raise ContextViolation(
                "CONTEXT_AUTHORITY_ESCALATION", f"{ref.kind}:{ref.ref_id} cannot be {ref.authority()}"
            )
        if ref.kind in spec.context_kinds or (
            ref.kind == "handoff" and ref.ref_id.rpartition(":")[2] in spec.input_ports
        ):
            self.authorized.append(ref)
        else:
            self.omitted.append((ref, "kind_not_authorized_for_agent"))

    def materialize(self, ref: ContextRef, data: bytes | BinaryIO | None = None) -> None:
        allowed = [a for a in self.authorized if (a.kind, a.ref_id) == (ref.kind, ref.ref_id)]
        if not allowed:
            raise ContextViolation(
                "CONTEXT_ACCESS_DENIED", f"{ref.kind}:{ref.ref_id} not authorized for {self.agent}"
            )
        if not any(a.authority() == ref.authority() for a in allowed):
            raise ContextViolation("CONTEXT_AUTHORITY_ESCALATION", "reference authority changed")
        if data is None:
            digest, size = ref.sha256, ref.size
        elif isinstance(data, bytes):
            digest, size = hashlib.sha256(data).hexdigest(), len(data)
        else:
            h = hashlib.sha256()
            size = 0
            while chunk := data.read(1 << 20):
                h.update(chunk)
                size += len(chunk)
            digest = h.hexdigest()
        observed = ContextRef(ref.kind, ref.ref_id, digest, size, ref.authority())
        if not ref.permits(observed) or not any(a.permits(observed) for a in allowed):
            raise ContextViolation("EVIDENCE_DIGEST_MISMATCH", "input differs from pinned reference")
        if observed not in self.selected:
            self.selected.append(observed)
        if observed not in self.materialized:
            self.materialized.append(observed)

    def input_digest(self) -> str:
        body = [[r.kind, r.ref_id, r.sha256] for r in self.materialized]
        return hashlib.sha256(json.dumps(body).encode()).hexdigest()

    def to_json(self) -> dict[str, Any]:
        def enc(r: ContextRef) -> dict[str, Any]:
            return {
                "kind": r.kind,
                "ref_id": r.ref_id,
                "sha256": r.sha256,
                "size": r.size,
                "authority_class": r.authority(),
            }

        spec = AGENTS[self.agent]
        return {
            "node_id": self.node_id,
            "agent": self.agent,
            "attempt_id": self.attempt_id,
            "tenant_id": self.tenant_id,
            "workspace_id": self.workspace_id,
            "capability_digest": spec.fingerprint(),
            "policy_digest": registry_digest(),
            "schema_digest": self.schema_digest,
            "skill_digests": list(self.skill_digests),
            "memory_entry_ids": list(self.memory_entry_ids),
            "token_accounting_mode": "none_deterministic",
            "budget_limits": self.budget_limits,
            "context_builder_version": CONTEXT_BUILDER_VERSION,
            "input_digest": self.input_digest(),
            "authorized": [enc(r) for r in self.authorized],
            "selected": [enc(r) for r in self.selected],
            "materialized": [enc(r) for r in self.materialized],
            "omitted": [{**enc(r), "reason": why} for r, why in self.omitted],
            "working_memory": self.working_memory.checkpoint() if self.working_memory else None,
            "assembly": self.assembly,
            "checkpoint": self.checkpoint,
            "resume": self.resume,
        }

    def persist(self, s: Session, job: Job) -> str:
        body = self.to_json()
        digest = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
        row = ContextManifestRow(
            id=new_id("ctx"),
            tenant_id=job.tenant_id,
            job_id=job.id,
            node_id=self.node_id,
            manifest=body,
            digest=digest,
        )
        s.add(row)
        s.flush()
        return row.id


# ---------------------------------------------------------------- working memory (FR-29.1)

Section = Literal["rules", "schema_tools", "evidence", "errors_experience", "output"]
SECTION_ORDER: tuple[Section, ...] = ("rules", "schema_tools", "evidence", "errors_experience", "output")
PINNED: frozenset[Section] = frozenset({"rules", "output"})


@dataclass(frozen=True)
class MemoryItem:
    section: Section
    item_id: str
    size: int
    required: bool = False
    priority: int = 0
    authority_class: AuthorityClass = "task_data"
    pointer: str | None = None


@dataclass
class WorkingMemory:
    """Fixed-order working set trimmed to a byte budget.

    ``rules`` (permissions, termination conditions) and ``output`` are pinned: trimming never removes or
    summarises them. Required items are kept atomically; if they alone exceed the budget the assembly
    fails with CONTEXT_REQUIRED_UNIT_TOO_LARGE rather than silently dropping evidence.
    """

    byte_budget: int
    items: list[MemoryItem] = field(default_factory=list)
    elided: list[tuple[str, str]] = field(default_factory=list)

    def add(self, item: MemoryItem) -> None:
        if item.section in ("rules",) and item.authority_class not in ("control", "policy"):
            raise ContextViolation("CONTEXT_AUTHORITY_ESCALATION", f"{item.item_id} cannot enter rules")
        if item.authority_class in PRIVILEGED and item.section not in ("rules",):
            raise ContextViolation("CONTEXT_LAYER_MISMATCH", f"{item.item_id} privileged outside rules")
        self.items.append(item)

    def ordered(self) -> list[MemoryItem]:
        return sorted(self.items, key=lambda i: SECTION_ORDER.index(i.section))

    def fit(self) -> list[MemoryItem]:
        keep = [i for i in self.items if i.section in PINNED or i.required]
        used = sum(i.size for i in keep)
        if used > self.byte_budget:
            raise ContextViolation("CONTEXT_REQUIRED_UNIT_TOO_LARGE", f"{used} > {self.byte_budget}")
        optional = sorted(
            (i for i in self.items if i not in keep), key=lambda i: (-i.priority, i.section, i.item_id)
        )
        for it in optional:
            if used + it.size <= self.byte_budget:
                keep.append(it)
                used += it.size
            else:
                self.elided.append((it.item_id, it.pointer or "budget"))
        self.items = keep
        return self.ordered()

    def checkpoint(self) -> dict[str, Any]:
        return {
            "byte_budget": self.byte_budget,
            "order": [[i.section, i.item_id, i.size, i.authority_class] for i in self.ordered()],
            "elided": [list(e) for e in self.elided],
            "pinned_sections": sorted(PINNED),
        }
