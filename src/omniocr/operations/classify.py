"""Classify, split and section a pinned revision (FR-21.4 / FR-09.5).

Pages score the share of a template's labelled fields that appear on them; a page is labelled only when
the best template clears ``MIN_SCORE`` and leads the runner-up by ``MARGIN``, otherwise it stays
unresolved with a reason. Splits are half-open page ranges ``[start, end)``; a page without any label
signal continues the preceding range and is marked ``inherited`` (continuation pages rarely repeat
labels), while an ambiguous page is never merged and forms its own unresolved range. Sections come from
numbered headings in reading order. Everything is deterministic and reads only the pinned IR."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from omniocr.domain.ir import DocumentRevision
from omniocr.schema.compiler import CompiledSchema

MIN_SCORE = 0.3
MARGIN = 0.1
MAX_SECTIONS = 500
HEADING = re.compile(
    r"^\s*(?:(第[一二三四五六七八九十百零\d]+(?:部分|[章节条部篇]))"
    r"|([一二三四五六七八九十]+、)"
    r"|(\d{1,2}(?:\.\d{1,2}){0,3})(?:\s+|[、．.]\s*)(?=[^\W\d_])"
    r"|([IVX]{1,5}\.)\s)"
)


@dataclass(frozen=True)
class PageClass:
    page_index: int
    label: str | None
    score: float
    scores: dict[str, float]
    reason: str | None  # NO_SIGNAL / AMBIGUOUS / FAILED_PAGE


@dataclass
class Range:
    start: int
    end: int  # exclusive
    label: str | None
    inherited_pages: list[int] = field(default_factory=list)
    reason: str | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "start": self.start,
            "end": self.end,
            "label": self.label,
            "status": "resolved" if self.label else "unresolved",
            "inherited_pages": self.inherited_pages,
            "reason": self.reason,
        }


def _page_text(rev: DocumentRevision) -> dict[int, str]:
    return {
        p.page_index: "\n".join(
            a.text
            for a in sorted(p.atoms, key=lambda a: a.reading_order)
            if (a.kind == "line" or (a.kind == "block" and a.attributes.get("text_unit") is True))
            and not a.attributes.get("superseded_by")
        )
        for p in rev.pages
    }


def classify_pages(rev: DocumentRevision, templates: dict[str, CompiledSchema]) -> list[PageClass]:
    # Aliases are alternative spellings of one signal. Repeated fields can share a label set.
    labels = {
        name: {frozenset(f.semantics.labels) for f in s.leaves() if f.semantics.labels}
        for name, s in templates.items()
    }
    texts = _page_text(rev)
    out = []
    for p in rev.pages:
        if p.outcome == "failed":
            out.append(PageClass(p.page_index, None, 0.0, {}, "FAILED_PAGE"))
            continue
        text = texts[p.page_index]
        scores = {
            name: round(sum(any(lab in text for lab in group) for group in labs) / len(labs), 4)
            if labs
            else 0.0
            for name, labs in labels.items()
        }
        ranked = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
        best, score = ranked[0] if ranked else (None, 0.0)
        second = ranked[1][1] if len(ranked) > 1 else 0.0
        if score < MIN_SCORE:
            out.append(PageClass(p.page_index, None, score, scores, "NO_SIGNAL"))
        elif score - second < MARGIN:
            out.append(PageClass(p.page_index, None, score, scores, "AMBIGUOUS"))
        else:
            out.append(PageClass(p.page_index, best, score, scores, None))
    return out


def split(classes: list[PageClass]) -> list[Range]:
    ranges: list[Range] = []
    for c in classes:
        cur = ranges[-1] if ranges else None
        if cur is not None and c.page_index < cur.end:
            raise ValueError("page indices must be strictly increasing")
        # Missing physical pages break inheritance, even when both labels match.
        if cur is not None and c.page_index != cur.end:
            cur = None
        if c.label is not None:
            if cur is not None and cur.label == c.label:
                cur.end += 1
            else:
                ranges.append(Range(c.page_index, c.page_index + 1, c.label))
        elif c.reason == "NO_SIGNAL" and cur is not None and cur.label is not None:
            cur.end += 1
            cur.inherited_pages.append(c.page_index)
        elif cur is not None and cur.label is None and cur.reason == c.reason:
            cur.end += 1
        else:
            ranges.append(Range(c.page_index, c.page_index + 1, None, reason=c.reason))
    return ranges


def document_label(classes: list[PageClass]) -> tuple[str | None, str | None]:
    labelled = {c.label for c in classes if c.label}
    if not labelled:
        return None, "NO_SIGNAL"
    if len(labelled) > 1:
        return None, "MIXED_DOCUMENT"
    return labelled.pop(), None


def _level(m: re.Match[str]) -> int:
    if m.group(1):
        return 1 if m.group(1).endswith(("章", "篇", "部", "部分")) else 2
    if m.group(2) or m.group(4):
        return 1
    return (m.group(3) or "").count(".") + 1


def sections(rev: DocumentRevision) -> tuple[list[dict[str, Any]], bool]:
    """Headings with their half-open page span ``[page, end_page)``; the span ends where the next heading
    of the same or higher level starts. Returns (sections, truncated)."""
    heads: list[dict[str, Any]] = []
    truncated = False
    for p in rev.pages:
        for a in sorted(p.atoms, key=lambda a: a.reading_order):
            if (
                not (a.kind == "line" or (a.kind == "block" and a.attributes.get("text_unit") is True))
                or a.attributes.get("superseded_by")
                or len(a.text) > 80
            ):
                continue
            m = HEADING.match(a.text)
            if not m:
                continue
            if len(heads) >= MAX_SECTIONS:
                truncated = True
                break
            heads.append(
                {
                    "atom_id": a.atom_id,
                    "page_index": p.page_index,
                    "level": _level(m),
                    "marker": m.group(0).strip(),
                    "title": a.text.strip()[:80],
                }
            )
    n_pages = max((p.page_index for p in rev.pages), default=-1) + 1
    for i, h in enumerate(heads):
        nxt = next((x for x in heads[i + 1 :] if x["level"] <= h["level"]), None)
        if nxt is None:
            h["end_page"] = n_pages
        else:
            h["end_page"] = nxt["page_index"] + (0 if nxt["page_index"] > h["page_index"] else 1)
    return heads, truncated
