"""Semantic schema diff (FR-32.3, FR-16.2 preview).

Changes are classified so a new version cannot silently break consumers: anything that can make a
previously valid result invalid, or change what a field means, is ``breaking``. Renames are detected
through shared aliases and reported as breaking for required fields. Jobs always keep the schema
snapshot they were pinned to, so a later version never rewrites an earlier result."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal

from omniocr.schema.compiler import CompiledField, CompiledSchema

Severity = Literal["compatible", "breaking", "semantic"]


@dataclass(frozen=True)
class Change:
    path: str
    kind: str
    severity: Severity
    detail: str = ""

    def to_json(self) -> dict[str, Any]:
        return {"path": self.path, "kind": self.kind, "severity": self.severity, "detail": self.detail}


@dataclass(frozen=True)
class Diff:
    changes: tuple[Change, ...]

    @property
    def breaking(self) -> bool:
        return any(c.severity == "breaking" for c in self.changes)

    def to_json(self) -> dict[str, Any]:
        return {"breaking": self.breaking, "changes": [c.to_json() for c in self.changes]}


def _bound(c: dict[str, Any], k: str) -> Decimal | None:
    return Decimal(c[k]) if k in c else None


def _constraint_changes(path: str, a: CompiledField, b: CompiledField) -> list[Change]:
    out: list[Change] = []
    ca, cb = a.constraints, b.constraints
    sev: Severity
    for k in ("maxLength", "maxItems"):
        if ca.get(k) != cb.get(k) and k in ca and k in cb:
            sev = "breaking" if cb[k] < ca[k] else "compatible"
            out.append(Change(path, f"{k}_changed", sev, f"{ca[k]} -> {cb[k]}"))
    for k in ("minLength", "minItems"):
        lo_a, lo_b = ca.get(k, 0), cb.get(k, 0)
        if lo_a != lo_b:
            out.append(
                Change(path, f"{k}_changed", "breaking" if lo_b > lo_a else "compatible", f"{lo_a} -> {lo_b}")
            )
    for k, upper in (
        ("minimum", False),
        ("maximum", True),
        ("exclusiveMinimum", False),
        ("exclusiveMaximum", True),
    ):
        x, y = _bound(ca, k), _bound(cb, k)
        if x != y:
            tighter = y is not None and (x is None or (y < x if upper else y > x))
            out.append(Change(path, f"{k}_changed", "breaking" if tighter else "compatible", f"{x} -> {y}"))
    if ca.get("multipleOf") != cb.get("multipleOf"):
        out.append(Change(path, "multipleOf_changed", "breaking" if "multipleOf" in cb else "compatible"))
    if ca.get("pattern") != cb.get("pattern"):
        sev = "compatible" if "pattern" not in cb else "breaking"
        out.append(Change(path, "pattern_changed", sev))
    ea, eb = ca.get("enum"), cb.get("enum")
    if ea != eb:
        if eb is None:
            sev = "compatible"
        elif ea is None:
            sev = "breaking"
        else:
            sev = "breaking" if set(map(repr, ea)) - set(map(repr, eb)) else "compatible"
        out.append(Change(path, "enum_changed", sev))
    if ca.get("format") != cb.get("format"):
        out.append(Change(path, "format_changed", "breaking", f"{ca.get('format')} -> {cb.get('format')}"))
    return out


def _semantic_changes(path: str, a: CompiledField, b: CompiledField) -> list[Change]:
    sa, sb = a.semantics, b.semantics
    out: list[Change] = []
    if sa.unit != sb.unit:
        out.append(Change(path, "unit_changed", "breaking", f"{sa.unit} -> {sb.unit}"))
    if sa.role != sb.role:
        out.append(Change(path, "role_changed", "breaking", f"{sa.role} -> {sb.role}"))
    if set(sa.context) != set(sb.context):
        out.append(Change(path, "context_changed", "semantic"))
    if sa.normalizer != sb.normalizer:
        out.append(Change(path, "normalizer_changed", "breaking", f"{sa.normalizer} -> {sb.normalizer}"))
    if (sa.derivation, sa.derived_from) != (sb.derivation, sb.derived_from):
        out.append(Change(path, "derivation_changed", "breaking"))
    if sa.key != sb.key:
        out.append(Change(path, "array_key_changed", "breaking", f"{sa.key} -> {sb.key}"))
    if sa.critical != sb.critical:
        out.append(Change(path, "critical_changed", "semantic", f"{sa.critical} -> {sb.critical}"))
    if sa.evidence_required != sb.evidence_required:
        sev: Severity = "breaking" if not sb.evidence_required else "semantic"
        out.append(Change(path, "evidence_required_changed", sev))
    if set(sa.relations) != set(sb.relations):
        out.append(Change(path, "relations_changed", "semantic"))
    if set(sa.regions) != set(sb.regions):
        out.append(Change(path, "regions_changed", "semantic"))
    if set(sa.labels) != set(sb.labels):
        out.append(Change(path, "aliases_changed", "semantic"))
    return out


def diff(old: CompiledSchema, new: CompiledSchema) -> Diff:
    a, b = old.by_path(), new.by_path()
    changes: list[Change] = []
    removed = sorted(set(a) - set(b))
    added = sorted(set(b) - set(a))
    renamed: dict[str, str] = {}
    for r in removed:
        labels = set(a[r].semantics.labels)
        parent = r.rsplit(".", 1)[0] if "." in r else ""
        for n in added:
            n_parent = n.rsplit(".", 1)[0] if "." in n else ""
            if n not in renamed.values() and n_parent == parent and labels & set(b[n].semantics.labels):
                renamed[r] = n
                break
    for r in removed:
        if r in renamed:
            changes.append(Change(r, "renamed", "breaking", f"{r} -> {renamed[r]}"))
        else:
            changes.append(Change(r, "removed", "breaking"))
    for n in added:
        if n in renamed.values():
            continue
        f = b[n]
        changes.append(
            Change(
                n,
                "added_required" if f.required else "added_optional",
                "breaking" if f.required and not f.nullable else "compatible",
            )
        )
    for path in sorted(set(a) & set(b)):
        fa, fb = a[path], b[path]
        if fa.type != fb.type:
            changes.append(Change(path, "type_changed", "breaking", f"{fa.type} -> {fb.type}"))
            continue
        if fa.required != fb.required:
            changes.append(Change(path, "required_changed", "breaking" if fb.required else "compatible"))
        if fa.nullable != fb.nullable:
            changes.append(Change(path, "nullable_changed", "breaking" if not fb.nullable else "compatible"))
        changes += _constraint_changes(path, fa, fb)
        changes += _semantic_changes(path, fa, fb)
    for r, n in renamed.items():
        changes += [
            Change(n, c.kind, c.severity, c.detail)
            for c in _constraint_changes(n, a[r], b[n]) + _semantic_changes(n, a[r], b[n])
            if c.kind != "aliases_changed"
        ]
    return Diff(tuple(changes))
