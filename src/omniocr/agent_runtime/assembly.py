"""Context assembly, reversible compaction and observation receipts (FR-37.2, FR-37.4, FR-37.5).

Assembly is deterministic: dedupe locators, pack required groups atomically, add optional groups in a
fixed tier order (relation -> nearby -> structural -> prior) while every resource axis fits, replace what
does not fit by a pointer, and shard required groups along their structural boundaries when they cannot
travel together. A required unit that cannot fit at all fails with CONTEXT_REQUIRED_UNIT_TOO_LARGE -
the call is never made pretending to cover it. Items are never truncated, so signs, units, negations and
footnote constraints inside an item stay intact.

Token counts use a conservative upper bound (UTF-8 bytes; every byte-level BPE token covers >= 1 byte),
so an estimate can be too large but never too small."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from omniocr.agent_runtime.context import ContextViolation

ESTIMATOR_VERSION = "utf8-bytes-upper-bound-1"
Tier = Literal["relation", "nearby", "structural", "prior"]
TIER_ORDER: tuple[Tier, ...] = ("relation", "nearby", "structural", "prior")


def token_upper_bound(text: str) -> int:
    return len(text.encode("utf-8"))


@dataclass(frozen=True)
class EvidenceItem:
    item_id: str
    locator: str  # e.g. "atom:a12@rev3" or "roi:p2:10,20,300,80@sha"; identical locators are duplicates
    text: str = ""
    group: str | None = None  # items of one group (row group, label+value) travel together
    tier: Tier = "nearby"
    required: bool = False
    images: int = 0
    image_bytes: int = 0
    authority_class: str = "untrusted_document"
    data_bytes: int = 0  # non-image payload passed by reference (artifact bytes), bound by its digest locator

    def wire_record(self) -> dict[str, str | int]:
        result: dict[str, str | int] = {
            "id": self.item_id,
            "locator": self.locator,
            "authority": self.authority_class,
            "data": self.text,
        }
        if self.data_bytes or self.image_bytes:
            result["bytes"] = self.data_bytes + self.image_bytes
        return result

    @property
    def tokens(self) -> int:
        return token_upper_bound(self.text) + self.data_bytes


@dataclass(frozen=True)
class Budget:
    window_tokens: int  # min(provider window, profile cap, remaining job budget), see effective_window
    max_images: int = 0
    max_image_bytes: int = 0
    max_request_bytes: int = 256 * 1024

    def __post_init__(self) -> None:
        if self.window_tokens <= 0:
            raise ContextViolation("CONTEXT_BUDGET_EXHAUSTED", "no input window left after reservations")


def effective_window(
    provider_window: int, profile_cap: int, remaining_job_tokens: int, output_reserve: int, safety_margin: int
) -> int:
    """Reserve the completion and a safety margin up front, from the smallest applicable limit."""
    return min(provider_window, profile_cap, remaining_job_tokens) - output_reserve - safety_margin


@dataclass
class Assembly:
    target: str
    prefix: list[tuple[str, str]]
    materialized: list[EvidenceItem] = field(default_factory=list)
    pointers: list[tuple[str, str]] = field(default_factory=list)
    omitted: list[tuple[str, str]] = field(default_factory=list)
    shards: list[list[str]] = field(default_factory=list)
    outcome: Literal["ok", "sharded"] = "ok"

    def wire_payload(self) -> bytes:
        """Stable prefix (control) first, then the task suffix; document text is data, never instructions."""
        body = {
            "prefix": [{"id": i, "text": t} for i, t in self.prefix],
            "target": self.target,
            "evidence": [e.wire_record() for e in self.materialized],
            "pointers": [{"id": i, "locator": loc} for i, loc in self.pointers],
        }
        return json.dumps(body, ensure_ascii=False, sort_keys=True).encode()

    @property
    def wire_digest(self) -> str:
        return hashlib.sha256(self.wire_payload()).hexdigest()

    def usage(self) -> dict[str, int]:
        return {
            "tokens_upper_bound": sum(token_upper_bound(t) for _, t in self.prefix)
            + sum(e.tokens for e in self.materialized)
            + sum(token_upper_bound(loc) for _, loc in self.pointers),
            "images": sum(e.images for e in self.materialized),
            "image_bytes": sum(e.image_bytes for e in self.materialized),
            "request_bytes": len(self.wire_payload())
            + sum(e.data_bytes + e.image_bytes for e in self.materialized),
        }

    def to_json(self) -> dict[str, Any]:
        return {
            "target": self.target,
            "token_estimator": ESTIMATOR_VERSION,
            "materialized": [e.item_id for e in self.materialized],
            "pointers": [list(p) for p in self.pointers],
            "omitted": [list(o) for o in self.omitted],
            "shards": self.shards,
            "outcome": self.outcome,
            "usage": self.usage(),
            "wire_digest": self.wire_digest,
        }


def _groups(items: Iterable[EvidenceItem]) -> list[list[EvidenceItem]]:
    by: dict[str, list[EvidenceItem]] = {}
    for it in items:
        by.setdefault(it.group or f"#{it.item_id}", []).append(it)
    out = [sorted(g, key=lambda e: e.item_id) for g in by.values()]
    return sorted(out, key=lambda g: (min(TIER_ORDER.index(e.tier) for e in g), g[0].item_id))


def _cost(g: Sequence[EvidenceItem]) -> tuple[int, int, int, int]:
    text = sum(e.tokens for e in g)
    # Include UTF-8, JSON escaping, optional size metadata and list separators.
    # A nonempty list owes one fewer separator than its element count.
    wire = sum(
        len(json.dumps(e.wire_record(), ensure_ascii=False).encode()) + e.data_bytes + e.image_bytes + 2
        for e in g
    )
    return text, sum(e.images for e in g), sum(e.image_bytes for e in g), wire


def assemble(
    target: str, control: Sequence[tuple[str, str]], items: Sequence[EvidenceItem], budget: Budget
) -> Assembly:
    asm = Assembly(target, list(control))
    seen: dict[str, str] = {}
    unique: list[EvidenceItem] = []
    for it in sorted(items, key=lambda e: (not e.required, TIER_ORDER.index(e.tier), e.item_id)):
        if it.locator in seen:
            asm.omitted.append((it.item_id, f"duplicate_locator:{seen[it.locator]}"))
            continue
        seen[it.locator] = it.item_id
        unique.append(it)
    required = [g for g in _groups(unique) if any(e.required for e in g)]
    optional = [g for g in _groups(unique) if not any(e.required for e in g)]
    base_tokens = sum(token_upper_bound(t) for _, t in control)
    base_wire = len(asm.wire_payload())
    limit = (budget.window_tokens, budget.max_images, budget.max_image_bytes, budget.max_request_bytes)
    base = [base_tokens, 0, 0, base_wire]

    def fits(usage: list[int]) -> bool:
        return all(u <= cap for u, cap in zip(usage, limit, strict=True))

    def add(usage: list[int], cost: tuple[int, int, int, int], *, first: bool) -> list[int]:
        result = [u + c for u, c in zip(usage, cost, strict=True)]
        if first:  # No comma and space before the first record of each JSON list.
            result[3] -= 2
        return result

    if not required and not fits(base):
        raise ContextViolation("CONTEXT_BUDGET_EXHAUSTED", "control input exceeds context budget")
    used = base
    shard: list[str] = []
    for g in required:
        cost = _cost(g)
        alone = add(base, cost, first=True)
        if not fits(alone):
            raise ContextViolation(
                "CONTEXT_REQUIRED_UNIT_TOO_LARGE",
                f"{target}: group {g[0].group or g[0].item_id} needs {alone} > {limit}",
            )
        combined = add(used, cost, first=not shard)
        if not fits(combined):
            asm.shards.append(shard)
            shard = []
            combined = alone
        used = combined
        shard.extend(e.item_id for e in g)
        if not asm.shards:
            asm.materialized.extend(g)
    if asm.shards:
        asm.shards.append(shard)
        asm.outcome = "sharded"
        for g in optional:
            asm.omitted.extend((e.item_id, "sharded_required_only") for e in g)
        return asm
    for g in optional:
        combined = add(used, _cost(g), first=not asm.materialized)
        if fits(combined):
            asm.materialized.extend(g)
            used = combined
            continue
        for e in g:
            size = len(json.dumps({"id": e.item_id, "locator": e.locator}, ensure_ascii=False).encode())
            pc = (token_upper_bound(e.locator), 0, 0, size + 2)
            combined = add(used, pc, first=not asm.pointers)
            if fits(combined):
                asm.pointers.append((e.item_id, e.locator))
                used = combined
            else:
                asm.omitted.append((e.item_id, "budget"))
    return asm


# ---------------------------------------------------------------- receipts (FR-37.5)

ReceiptState = Literal[
    "prepared",
    "sent",
    "response_recorded",
    "unknown_delivery",
    "cache_hit",
    "failed",
    "abandoned",
    "blocked",
    "reused",
]


@dataclass(frozen=True)
class ObservationReceipt:
    invocation_id: str
    attempt_id: int
    materialized_ids: tuple[str, ...]
    wire_digest: str
    tenant_id: str
    workspace_id: str
    state: ReceiptState


def receipt_from_invocation(row: Any) -> ObservationReceipt:
    """The invocation ledger row is the durable receipt: what was materialized, the wire digest, and
    the delivery state recorded before and after the call."""
    if not row.receipt_workspace:
        raise ContextViolation("CONTEXT_ACCESS_DENIED", "read the scoped invocation ledger first")
    state: ReceiptState = {
        "intent": "prepared",
        "sent": "sent",
        "succeeded": "cache_hit" if row.delivery == "cache" else "response_recorded",
        "failed": "failed",
        "abandoned": "abandoned",
        "blocked": "blocked",
        "reused": "reused",
        "unknown_delivery": "unknown_delivery",
    }.get(row.state, "prepared")
    return ObservationReceipt(
        row.id,
        int(row.attempt),
        tuple(row.materialized or ()),
        row.wire_digest or "",
        row.tenant_id,
        row.receipt_workspace,
        state,
    )


def check_citations(receipt: ObservationReceipt, cited: Iterable[str], attempt_id: int) -> list[str]:
    """A result may cite only what this attempt actually received, from a confirmed response."""
    errors = []
    if receipt.attempt_id != attempt_id:
        errors.append("RECEIPT_FROM_OTHER_ATTEMPT")
    if receipt.state != "response_recorded":
        errors.append(f"RECEIPT_NOT_CONFIRMED:{receipt.state}")
    have = set(receipt.materialized_ids)
    errors.extend(f"CITATION_NOT_MATERIALIZED:{c}" for c in sorted(set(cited)) if c not in have)
    return errors


def evidence_cache_key(
    security_domain: str,
    authorization_class: str,
    input_digest: str,
    model: str,
    transform: str,
    policy_digest: str,
    tool_version: str,
) -> str:
    """Internal cache partition. A hit must still pass authorization and budget checks; a provider
    prefix cache grants no read permission and has no evidentiary meaning."""
    parts = [
        security_domain,
        authorization_class,
        input_digest,
        model,
        transform,
        policy_digest,
        tool_version,
    ]
    if not all(parts):
        raise ValueError("every cache partition component is required")
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()


# ---------------------------------------------------------------- compaction (FR-37.4)

PROTECTED_KINDS = frozenset(
    {"source", "atom_evidence", "receipt", "null_or_conflict", "open_scope", "reason", "budget"}
)
OFFLOADABLE_KINDS = frozenset({"tool_output", "progress_note"})


@dataclass(frozen=True)
class WorkEntry:
    entry_id: str
    kind: str
    ref: str
    digest: str
    size: int
    seq: int


@dataclass
class Checkpoint:
    kept: list[WorkEntry]
    pointers: list[WorkEntry]
    byte_budget: int
    version: str = "ckpt-1"

    @property
    def digest(self) -> str:
        body = [
            self.version,
            [[e.entry_id, e.digest] for e in self.kept],
            [[e.entry_id, e.ref, e.digest] for e in self.pointers],
        ]
        return hashlib.sha256(json.dumps(body).encode()).hexdigest()


def compact(entries: Sequence[WorkEntry], byte_budget: int) -> Checkpoint:
    """Offload the oldest offloadable entries to pointers until the working set fits. Protected kinds
    are never elided or summarised."""
    unknown = [e.kind for e in entries if e.kind not in PROTECTED_KINDS | OFFLOADABLE_KINDS]
    if unknown:
        raise ValueError(f"unclassified working-set kinds: {sorted(set(unknown))}")
    kept = sorted(entries, key=lambda e: e.seq)
    used = sum(e.size for e in kept)
    pointers: list[WorkEntry] = []
    for e in [x for x in kept if x.kind in OFFLOADABLE_KINDS]:
        if used <= byte_budget:
            break
        kept.remove(e)
        pointers.append(e)
        used -= e.size
    if used > byte_budget:
        raise ContextViolation(
            "CONTEXT_REQUIRED_UNIT_TOO_LARGE", f"protected working set {used} > {byte_budget}"
        )
    return Checkpoint(kept, pointers, byte_budget)


def rehydrate(
    cp: Checkpoint, resolve: Callable[[str], bytes]
) -> tuple[list[tuple[str, bytes]], list[tuple[str, str]]]:
    """Reload offloaded entries through the caller's *current* authorization. Revoked, deleted or
    changed material is reported, never reconstructed from a summary."""
    restored: list[tuple[str, bytes]] = []
    missing: list[tuple[str, str]] = []
    for e in cp.pointers:
        try:
            data = resolve(e.ref)
        except (OSError, LookupError) as exc:
            missing.append((e.entry_id, f"EVIDENCE_NO_LONGER_ACCESSIBLE:{type(exc).__name__}"))
            continue
        if hashlib.sha256(data).hexdigest() != e.digest:
            missing.append((e.entry_id, "EVIDENCE_DIGEST_MISMATCH"))
            continue
        restored.append((e.entry_id, data))
    return restored, missing
