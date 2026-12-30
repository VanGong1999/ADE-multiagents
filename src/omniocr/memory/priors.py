"""Approved field aliases as label priors for one job's extraction (FR-29.3).

An alias only widens which printed label may introduce a field's value; grounding still requires the value
in a cited atom of the current revision, and role checks still apply. An alias that overlaps another
field's label or section cue (either contains the other) would make label ownership ambiguous, so it is
refused for this job instead of silently re-assigning values."""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from typing import Any

from omniocr.schema.compiler import CompiledSchema


@dataclass
class AppliedPriors:
    schema: CompiledSchema
    applied: dict[str, tuple[str, str]] = field(default_factory=dict)  # alias -> (entry id, field path)
    refused: list[tuple[str, str]] = field(default_factory=list)  # (entry id, reason)


def apply_aliases(schema: CompiledSchema, entries: list[Any]) -> AppliedPriors:
    by_path = schema.by_path()
    owned: list[tuple[str, str]] = []
    for f in schema.fields:
        for lab in (*f.semantics.labels, *f.semantics.context):
            owned.append((lab, f.path))
    added: dict[str, list[str]] = {}
    out = AppliedPriors(schema)
    for e in entries:
        path, alias = str(e.value.get("field", "")), str(e.value.get("alias", ""))
        target = by_path.get(path)
        if target is None or not target.is_leaf:
            out.refused.append((e.id, "FIELD_NOT_IN_SCHEMA"))
            continue
        if alias in target.semantics.labels:
            out.refused.append((e.id, "ALREADY_A_LABEL"))
            continue
        clash = [p for lab, p in owned if p != path and (alias in lab or lab in alias)]
        if clash:
            out.refused.append((e.id, f"ALIAS_COLLISION:{sorted(set(clash))[0]}"))
            continue
        if alias in out.applied:
            out.refused.append((e.id, "DUPLICATE_ALIAS"))
            continue
        out.applied[alias] = (e.id, path)
        owned.append((alias, path))
        added.setdefault(path, []).append(alias)
    if not added:
        return out
    fields = [
        dataclasses.replace(
            f, semantics=dataclasses.replace(f.semantics, aliases=f.semantics.aliases + tuple(added[f.path]))
        )
        if f.path in added
        else f
        for f in schema.fields
    ]
    out.schema = CompiledSchema(schema.digest, fields, schema.source, schema.title, list(schema.warnings))
    return out
