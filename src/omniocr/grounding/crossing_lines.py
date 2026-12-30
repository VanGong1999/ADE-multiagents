"""Link unassigned line boxes to conflicted ruled cells, without assigning text to a cell."""

from typing import Any

from omniocr.domain.transcript import transcript_atoms
from omniocr.grounding.tables import Box, _overlaps

MAX_COMPARISONS = 250_000
MAX_LINKS = 4096


def _box(atom: dict[str, Any]) -> Box:
    xs, ys = zip(*atom["polygon"], strict=True)
    return min(xs), min(ys), max(xs), max(ys)


def crossing_lines(page: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Return only identifiers from the caller's authorized, active page revision."""
    atoms = transcript_atoms(page["atoms"])
    tables = {
        a["atom_id"]: {"reported": a["attributes"]["straddling_lines"], "lines": [], "incomplete": False}
        for a in atoms
        if a["kind"] == "table"
        and a.get("attributes", {}).get("source") == "cv_ruled_tables"
        and a["attributes"].get("straddling_lines")
    }
    if not tables:
        return {}
    cell_ids = {a["atom_id"] for a in atoms if a["kind"] == "cell"}
    conflicts = [
        (a["parent_id"], a["atom_id"], _box(a))
        for a in atoms
        if a["kind"] == "cell"
        and a.get("parent_id") in tables
        and a.get("polygon")
        and a.get("attributes", {}).get("content") == "conflict"
    ]
    lines = sorted(
        (
            a
            for a in atoms
            if a["kind"] == "line"
            and a.get("parent_id") not in cell_ids
            and a.get("text", "").strip()
            and a.get("polygon")
        ),
        key=lambda a: a.get("reading_order") or 0,
    )
    comparisons = links = 0
    for line in lines:
        if comparisons + len(conflicts) > MAX_COMPARISONS or links + len(conflicts) > MAX_LINKS:
            for table in tables.values():
                table["incomplete"] = True
            break
        comparisons += len(conflicts)
        hits: dict[str, list[str]] = {}
        box = _box(line)
        for tid, cid, cell in conflicts:
            if _overlaps(box, cell):
                hits.setdefault(tid, []).append(cid)
                links += 1
        for tid, ids in hits.items():
            tables[tid]["lines"].append({"line_id": line["atom_id"], "cells": ids})
    for table in tables.values():
        if len(table["lines"]) != table["reported"]:
            table["incomplete"] = True
    return tables
