"""Project calculations onto the visible, reviewed inputs without rewriting the source revision."""

from collections import defaultdict, deque
from typing import Any

Field = dict[str, Any]
INVALIDATED = "DERIVATION_INVALIDATED"
WITHHELD = "DERIVATION_WITHHELD"


def _derived(field: Field) -> bool:
    original = (field.get("review") or {}).get("source_provenance")
    return (original or field.get("provenance") or {}).get("kind") == "derived"


def affected(fields: list[Field], changed: set[str]) -> set[str]:
    """Follow dependencies through inferred sums, stopping at independently observed values."""
    downstream: dict[str, set[str]] = defaultdict(set)
    derived = set()
    for f in fields:
        path = f.get("path") or f.get("name")
        if not path:
            continue
        review = f.get("review") or {}
        if _derived(f):
            derived.add(path)
        for formula in (
            f.get("derivation"),
            review.get("source_derivation"),
            f.get("provenance"),
            review.get("source_provenance"),
        ):
            for source in (formula or {}).get("inputs", []):
                downstream[source].add(path)
    queue = deque(changed)
    seen = set(changed)
    result: set[str] = set()
    while queue:
        for path in downstream.get(queue.popleft(), ()):
            result.add(path)
            if path in derived and path not in seen:
                queue.append(path)
                seen.add(path)
    return result


def prune_calculations(fields: list[Field]) -> None:
    """Drop stale checks. A purely calculated value has no independent reading to retain."""
    hidden: set[str] = set()
    edits: set[str] = set()
    paths = {f.get("path") or f.get("name") for f in fields}
    for f in fields:
        path = f.get("path") or f.get("name")
        if not path:
            continue
        for formula in (f.get("derivation"), (f.get("review") or {}).get("source_derivation")):
            hidden.update(dep for dep in (formula or {}).get("inputs", []) if dep not in paths)
        if "REDACTED_BY_ACL" in f.get("reasons", []):
            hidden.add(path)
        if (f.get("review") or {}).get("decision") in ("correct", "reject"):
            edits.add(path)
    restricted = affected(fields, hidden) if hidden else set()
    stale = affected(fields, edits) if edits else set()
    for f in fields:
        path = f.get("path") or f.get("name")
        if path not in restricted and (path not in stale or path in edits):
            continue
        sensitive = path in restricted
        reasons = set(f.get("reasons", [])) - {"DERIVATION_MISMATCH", "DERIVED_NOT_OBSERVED"}
        reasons.add(WITHHELD if sensitive else INVALIDATED)
        f.pop("derivation", None)
        if sensitive and f.get("review"):
            f["review"].pop("source_derivation", None)
        if _derived(f):
            f.update(normalized=None, raw=None, provenance=None, p_correct=None, disposition="needs_review")
            f.pop("review", None)
            if sensitive:
                f.update(evidence=[], alternatives=[])
                f.pop("unsupported_value", None)
                f.pop("cny_check", None)
                reasons.add("REDACTED_BY_ACL")
        f["reasons"] = sorted(reasons)
