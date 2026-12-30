"""Optional display groups for a complete, observed spanning line. No new evidence."""

from collections import Counter, defaultdict
from typing import Any


def source_rows(doc: dict[str, Any], hits: list[dict[str, Any]]) -> list[dict[str, Any]]:
    visible = {h["atom_id"]: h for h in hits if h.get("review_required") and h.get("kind") == "line"}
    if len(visible) < 2 or len({h["atom_id"] for h in hits}) != len(hits):
        return []
    pages = {h["page_index"] for h in visible.values()}
    atoms = [a for p in doc["pages"] if p["page_index"] in pages for a in p["atoms"]]
    index = {a["atom_id"]: a for a in atoms}
    if len(index) != len(atoms):
        return []
    ids = {cid for aid in visible for cid in index.get(aid, {}).get("candidate_ids", [])}
    lines = [c for c in doc.get("candidates", []) if c["candidate_id"] in ids and c["granularity"] == "line"]
    candidates = {c["candidate_id"]: c for c in lines}
    if len(candidates) != len(lines):
        return []
    uses = Counter(
        cid for a in atoms if a["kind"] == "line" for cid in a.get("candidate_ids", []) if cid in ids
    )
    groups: dict[str, list[tuple[str, int, int, str]]] = defaultdict(list)
    for aid, h in visible.items():
        a = index.get(aid)
        if (
            not a
            or a["kind"] != "line"
            or not a.get("polygon")
            or not h.get("polygon")
            or a.get("text") != h.get("text")
        ):
            continue
        cell = index.get(a.get("parent_id", ""), {})
        table = index.get(cell.get("parent_id", ""), {})
        ca = cell.get("attributes", {})
        ta = table.get("attributes", {})
        row, col = ca.get("row"), ca.get("col")
        if (
            cell.get("kind") != "cell"
            or table.get("kind") != "table"
            or ta.get("source") != "cv_ruled_tables"
            or ta.get("irregular") is not False
            or ca.get("row_span") != 1
            or ca.get("col_span") != 1
            or ca.get("content") != "text"
            or type(row) is not int
            or type(col) is not int
            or not 0 <= row < ta.get("rows", 0)
            or not 0 <= col < ta.get("cols", 0)
        ):
            continue
        refs = [candidates[k] for k in a.get("candidate_ids", []) if k in candidates]
        if len(refs) != 2 or {c["engine_id"] for c in refs} != {"E09", "E10"}:
            continue
        shared, single = sorted(refs, key=lambda c: c["engine_id"])
        if (
            any(x.get("page_index") != h["page_index"] for x in [a, cell, table, *refs])
            or uses[single["candidate_id"]] != 1
            or single["text"] != h["text"]
            or not shared["text"]
            or not single["text"]
            or len(h.get("readings", [])) != 2
            or {"engine": "E09", "text": shared["text"], "scope": "multiple_regions"} not in h["readings"]
            or {"engine": "E10", "text": single["text"]} not in h["readings"]
        ):
            continue
        groups[shared["candidate_id"]].append((table["atom_id"], row, col, aid))
    rows = []
    for cid, items in groups.items():
        if (
            len(items) == uses[cid]
            and len(items) >= 2
            and len({x[:2] for x in items}) == 1
            and len({x[2] for x in items}) == len(items)
        ):
            rows.append(
                {
                    "row_index": items[0][1],
                    "members": [{"atom_id": aid, "column_index": col} for _, _, col, aid in sorted(items)],
                }
            )
    return rows
