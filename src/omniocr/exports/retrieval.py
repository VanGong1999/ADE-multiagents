"""Bounded in-memory lexical retrieval from trusted local strict-transcription exports."""

from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
from collections import Counter
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class CellRegion(BaseModel):
    model_config = ConfigDict(strict=True, allow_inf_nan=False)
    bbox: list[float] | None = Field(min_length=4, max_length=4)
    localization: Literal["native", "aligned", "unavailable", "estimated"] | None


class CellEvidence(BaseModel):
    model_config = ConfigDict(strict=True)
    atom_id: str = Field(min_length=1)
    text: str | None
    row: int | None = Field(ge=0)
    col: int | None = Field(ge=0)
    row_span: int | None = Field(ge=1)
    col_span: int | None = Field(ge=1)
    region: CellRegion
    candidate_ids: list[str]
    content: str | None


class Chunk(BaseModel):
    model_config = ConfigDict(strict=True)
    mode: Literal["strict_transcription"]
    doc_id: str
    revision: int = Field(ge=1)
    chunk_id: str
    index_key: str
    source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    text_sha256: str
    page_index: int = Field(ge=0)
    page_number: int
    kind: Literal["line", "block", "table"]
    text: str
    disposition: str
    requires_review: bool
    region: dict[str, Any]
    heading_ancestry: list[str]
    candidate_ids: list[str]
    cells: list[CellEvidence] = Field(default_factory=list, exclude=True)
    rows: list[list[str]] | None = Field(default=None, exclude=True)
    source_span: list[int] | None = Field(default=None, min_length=2, max_length=2)
    text_stream_id: str | None = None


def _terms(text: str) -> list[str]:
    result: list[str] = []
    for token in re.findall(
        r"[\u3400-\u9fff]+|[a-z0-9]+(?:[.][0-9]+)?", unicodedata.normalize("NFKC", text).casefold()
    ):
        if token[0] >= "\u3400" and len(token) > 1:
            result.extend(token[i : i + 2] for i in range(len(token) - 1))
        else:
            result.append(token)
    return result


def _hit(chunk: Chunk, score: float, wanted: set[str]) -> dict[str, Any]:
    hit = chunk.model_dump() | {"bm25": round(score, 6)}
    if chunk.kind != "table":
        return hit
    hit["matched_cells"] = []
    # Old exports and unresolved grids supply table-level evidence only.
    if chunk.rows is None or not chunk.cells:
        return hit
    if json.dumps(chunk.rows, ensure_ascii=False) != chunk.text:
        raise ValueError("inconsistent table text")
    height = len(chunk.rows)
    width = len(chunk.rows[0]) if height else 0
    if not width or any(len(row) != width for row in chunk.rows):
        raise ValueError("invalid table shape")
    occupied: set[tuple[int, int]] = set()
    ids: set[str] = set()
    for cell in chunk.cells:
        r, c = cell.row, cell.col
        if r is None or c is None or cell.atom_id in ids:
            raise ValueError("ambiguous cell")
        ids.add(cell.atom_id)
        bottom, right = r + (cell.row_span or 1), c + (cell.col_span or 1)
        if bottom > height or right > width or chunk.rows[r][c] != (cell.text or ""):
            raise ValueError("inconsistent cell")
        for i in range(r, bottom):
            for j in range(c, right):
                if (i, j) in occupied or ((i, j) != (r, c) and chunk.rows[i][j]):
                    raise ValueError("overlapping cell")
                occupied.add((i, j))
        if not chunk.requires_review and cell.content in {"unread", "conflict"}:
            raise ValueError("unreviewed cell")
        if cell.text and wanted.intersection(_terms(cell.text)):
            hit["matched_cells"].append(cell.model_dump())
    return hit


def retrieve(paths: list[Path], query: str, limit: int = 5, review_only: bool = False) -> dict[str, Any]:
    """BM25 over one bounded set. Never mix revisions or admit missing review flags."""
    if not 0 < len(paths) <= 100 or not 0 < len(query) <= 256 or not 1 <= limit <= 50:
        raise ValueError("limits")
    wanted = set(_terms(query))
    if not wanted:
        raise ValueError("empty query")
    remaining = 16 * 1024 * 1024
    docs: dict[str, tuple[int, str]] = {}
    seen: dict[str, str] = {}
    excluded = total = length = 0
    candidates = []
    df: Counter[str] = Counter()
    for path in paths:
        if not path.is_file() or path.stat().st_size > remaining:
            raise ValueError("size")
        with path.open("rb") as stream:
            while raw := stream.readline(262145):
                remaining -= len(raw)
                if remaining < 0 or len(raw) > 262144 or len(seen) >= 50000:
                    raise ValueError("size")
                c = Chunk.model_validate_json(raw)
                version = (c.revision, c.source_sha256)
                if (
                    c.index_key != f"{c.doc_id}/r{c.revision}/{c.chunk_id}"
                    or c.page_number != c.page_index + 1
                    or docs.setdefault(c.doc_id, version) != version
                    or hashlib.sha256(c.text.encode()).hexdigest() != c.text_sha256
                    or (not c.requires_review and c.disposition != "accepted")
                ):
                    raise ValueError("inconsistent export")
                signature = hashlib.sha256(raw.rstrip()).hexdigest()
                if c.index_key in seen:
                    if signature != seen[c.index_key]:
                        raise ValueError("conflicting duplicate")
                    continue
                seen[c.index_key] = signature
                if c.requires_review != review_only:
                    excluded += 1
                    continue
                terms = _terms(c.text)
                total += 1
                length += len(terms)
                freq = Counter(word for word in terms if word in wanted)
                if freq:
                    df.update(freq.keys())
                    candidates.append((c, len(terms), freq))
    ranked = []
    for chunk, n, counts in candidates:
        norm = 1.2 * (0.25 + 0.75 * n * total / length)
        score = sum(
            math.log(1 + (total - df[w] + 0.5) / (df[w] + 0.5)) * 2.2 * f / (norm + f)
            for w, f in counts.items()
        )
        ranked.append((score, chunk))
    ranked.sort(key=lambda pair: (-pair[0], pair[1].index_key))
    return {
        "scope": "review_only" if review_only else "accepted",
        "eligible": total,
        "excluded": excluded,
        "hits": [_hit(row, score, wanted) for score, row in ranked[:limit]],
    }
