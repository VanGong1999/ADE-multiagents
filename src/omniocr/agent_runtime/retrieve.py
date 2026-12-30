"""Just-in-time evidence retrieval over one pinned revision (FR-37.3).

The caller performs the server-side prefilter before anything here runs: tenant and workspace through the
scoped repository, the live (non-tombstoned) document, one fixed revision, the caller's task pages and
ACL redaction of hidden kinds. This module then answers exact lookups only - atom handles, field
evidence, table IDs, a bounded literal substring and reading-order adjacency (which may cross into a
neighbouring page that is itself in scope). There is no general search index, no vector store and no
free-form path. Results are bounded, ordered by (page, reading order, atom ID), and carry explicit coverage
for the atoms the caller declared required, so "not found", "out of scope" and "cut by the limit" are
never conflated. The receipt digest binds the query, the effective page scope and every returned handle
with its text digest; a decision can later prove which evidence was actually observed.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

AtomRef = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.:\-]{1,80}$")]
FieldRef = Annotated[str, StringConstraints(min_length=1, max_length=200)]
MAX_LIMIT = 200
MAX_ADJACENT = 3
REQUESTED = ("atom", "field", "table", "required")


class EvidenceQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    atoms: list[AtomRef] = Field(default_factory=list, max_length=50)
    fields: list[FieldRef] = Field(default_factory=list, max_length=20)
    tables: list[AtomRef] = Field(default_factory=list, max_length=10)
    text: str | None = Field(default=None, min_length=1, max_length=100)
    pages: list[Annotated[int, Field(ge=0, le=100_000)]] | None = Field(default=None, max_length=50)
    adjacent: int = Field(default=0, ge=0, le=MAX_ADJACENT)
    required: list[AtomRef] = Field(default_factory=list, max_length=50)
    limit: int = Field(default=50, ge=1, le=MAX_LIMIT)


@dataclass(frozen=True)
class Hit:
    handle: str
    atom_id: str
    page_index: int
    kind: str
    text: str
    polygon: list[list[float]] | None
    localization: str
    matched_by: tuple[str, ...]

    def to_json(self) -> dict[str, Any]:
        return {
            "handle": self.handle,
            "atom_id": self.atom_id,
            "page_index": self.page_index,
            "kind": self.kind,
            "text": self.text,
            "polygon": self.polygon,
            "localization": self.localization,
            "matched_by": list(self.matched_by),
        }


@dataclass
class Retrieval:
    hits: list[Hit]
    pages: list[int]
    coverage: dict[str, Any]
    truncated: bool
    problems: list[str] = field(default_factory=list)
    digest: str = ""

    def handles(self) -> list[str]:
        return [h.handle for h in self.hits]


def handle(document_id: str, revision: int, atom_id: str) -> str:
    return f"{document_id}@{revision}#{atom_id}"


def retrieve(
    bundle: dict[str, Any],
    query: EvidenceQuery,
    *,
    allowed_pages: set[int] | None = None,
    browse_lines: bool = False,
) -> Retrieval:
    """``bundle`` is an already redacted revision bundle; ``allowed_pages`` is the task's page scope."""
    doc = bundle["document"]
    doc_id, rev = doc["document_id"], int(doc["revision"])
    present = {int(p["page_index"]) for p in doc["pages"]}
    scope = present
    if query.pages is not None:
        scope &= set(query.pages)
    if allowed_pages is not None:
        scope &= allowed_pages
    every: dict[str, dict[str, Any]] = {a["atom_id"]: a for p in doc["pages"] for a in p["atoms"]}
    seq = [
        a
        for p in sorted(doc["pages"], key=lambda p: p["page_index"])
        if p["page_index"] in scope
        for a in sorted(p["atoms"], key=lambda a: (a["reading_order"], a["atom_id"]))
    ]
    pos = {a["atom_id"]: i for i, a in enumerate(seq)}
    matched: dict[str, set[str]] = {}
    problems: list[str] = []

    def take(atom_id: str, why: str) -> None:
        if atom_id in pos:
            matched.setdefault(atom_id, set()).add(why)

    for a in query.atoms:
        if a not in every:
            problems.append(f"UNKNOWN_ATOM:{a}")
        elif a not in pos:
            problems.append(f"OUT_OF_SCOPE:{a}")
        take(a, "atom")
    by_field = {f["name"]: f for f in bundle.get("fields", [])}
    for name in query.fields:
        f = by_field.get(name)
        if f is None:
            problems.append(f"UNKNOWN_FIELD:{name}")
            continue
        for ev in f.get("evidence", []):
            take(ev["atom_id"], f"field:{name}")
    children: dict[str, list[str]] = {}
    for atom in every.values():
        if atom.get("parent_id"):
            children.setdefault(atom["parent_id"], []).append(atom["atom_id"])
    for t in query.tables:
        if every.get(t, {}).get("kind") != "table":
            problems.append(f"UNKNOWN_TABLE:{t}")
            continue
        stack = [t]
        while stack:
            cur = stack.pop()
            take(cur, f"table:{t}")
            stack.extend(children.get(cur, []))
    for a in query.required:
        take(a, "required")
    if browse_lines:
        for a in seq:
            if a["kind"] == "line":
                take(a["atom_id"], "page_line")
    if query.text:
        needle = query.text
        for a in seq:
            if a["kind"] in ("line", "cell", "word") and needle in (a.get("text") or ""):
                take(a["atom_id"], "text")
    if query.adjacent:
        lines = [i for i, a in enumerate(seq) if a["kind"] == "line"]
        line_rank = {seq[i]["atom_id"]: r for r, i in enumerate(lines)}
        for atom_id in list(matched):
            r = line_rank.get(atom_id)
            if r is None:
                continue
            for d in range(1, query.adjacent + 1):
                for rr in (r - d, r + d):
                    if 0 <= rr < len(lines):
                        take(seq[lines[rr]]["atom_id"], "adjacent")

    def priority(atom_id: str) -> tuple[int, int]:
        requested = any(w.split(":", 1)[0] in REQUESTED for w in matched[atom_id])
        return (0 if requested else 1, pos[atom_id])

    ranked = sorted(matched, key=priority)
    kept = sorted(ranked[: query.limit], key=lambda i: (pos[i], i))
    hits = [
        Hit(
            handle(doc_id, rev, i),
            i,
            int(every[i]["page_index"]),
            every[i]["kind"],
            every[i].get("text") or "",
            every[i].get("polygon"),
            every[i].get("localization", "unavailable"),
            tuple(sorted(matched[i])),
        )
        for i in kept
    ]
    found = set(kept)
    missing = {}
    for a in query.required:
        if a in found:
            continue
        missing[a] = "NOT_FOUND" if a not in every else "OUT_OF_SCOPE" if a not in pos else "TRUNCATED"
    coverage = {
        "required": list(query.required),
        "found": [a for a in query.required if a in found],
        "missing": missing,
        "complete": not missing,
    }
    out = Retrieval(hits, sorted(scope), coverage, len(ranked) > query.limit, problems)
    out.digest = receipt_digest(doc_id, rev, query, out)
    return out


def receipt_digest(doc_id: str, rev: int, query: EvidenceQuery, r: Retrieval) -> str:
    body = {
        "document": doc_id,
        "revision": rev,
        "query": query.model_dump(mode="json"),
        "pages": r.pages,
        "hits": [[h.handle, hashlib.sha256(h.text.encode()).hexdigest()] for h in r.hits],
    }
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
