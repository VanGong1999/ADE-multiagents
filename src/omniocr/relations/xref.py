"""Sections and cross-references (FR-18.5).

Headings are recognised only by explicit numbering (第三章 / 第5条 / 1.2 / 附件2 / Article 4 / Section 2.1).
References in body text (见第5条, 详见附件2, 第3页, see Section 2.1, 注①) resolve to a section with the same
normalised key, to a page, or to a footnote line. Page references use printed page labels when the
revision records them; otherwise the page is matched by physical number and flagged, because printed
labels and page_index are different things. A reference to another document (文号 such as
国办发〔2024〕12号) resolves only against an explicitly authorised collection of keys; a key that is not in
the collection is ``unresolved`` and a key with several targets is ``ambiguous``. Nothing is fetched."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from omniocr.domain.ir import Atom, DocumentRevision

CN_NUM = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}

HEADING = [
    ("chapter", re.compile(r"^\s*第([一二三四五六七八九十百零两\d]+)章\s*(.*)$")),
    ("article", re.compile(r"^\s*第([一二三四五六七八九十百零两\d]+)条\s*(.*)$")),
    ("attachment", re.compile(r"^\s*附件\s*([一二三四五六七八九十\d]+)\s*[:：]?\s*(.*)$")),
    ("section", re.compile(r"^\s*(\d+(?:\.\d+){0,3})[.、\s]\s*([^\d\s.,，%].*)$")),
    ("article", re.compile(r"^\s*Article\s+(\d+)\b\.?\s*(.*)$", re.IGNORECASE)),
    ("section", re.compile(r"^\s*Section\s+(\d+(?:\.\d+)*)\b\.?\s*(.*)$", re.IGNORECASE)),
]
REFS = [
    ("chapter", re.compile(r"第([一二三四五六七八九十百零两\d]+)章")),
    ("article", re.compile(r"第([一二三四五六七八九十百零两\d]+)条")),
    ("attachment", re.compile(r"附件\s*([一二三四五六七八九十\d]+)")),
    ("page", re.compile(r"第\s*(\d+)\s*页|\bpage\s+(\d+)\b", re.IGNORECASE)),
    ("section", re.compile(r"\bSection\s+(\d+(?:\.\d+)*)", re.IGNORECASE)),
    ("article", re.compile(r"\bArticle\s+(\d+)", re.IGNORECASE)),
]
FOOTNOTE_MARK = re.compile(r"[①②③④⑤⑥⑦⑧⑨⑩]|\[(\d{1,2})\]")
DOC_NO = re.compile(r"[\u4e00-\u9fa5]{1,8}[〔\[(（]\d{4}[〕\])）]\s*\d{1,4}\s*号")
LEAD_IN = re.compile(r"^(?:依据|根据|按照|参照|依照|遵照|详见|参见|执行|见|按|据|依)+")
MAX_HEADING_CHARS = 60


def cn_int(s: str) -> int | None:
    if s.isdigit():
        return int(s)
    total, cur = 0, 0
    for ch in s:
        if ch == "十":
            total += (cur or 1) * 10
            cur = 0
        elif ch == "百":
            total += (cur or 1) * 100
            cur = 0
        elif ch in CN_NUM:
            cur = CN_NUM[ch]
        else:
            return None
    return total + cur


def _key(kind: str, raw: str) -> str:
    if kind == "section":
        return f"section:{raw}"
    n = cn_int(raw)
    return f"{kind}:{n if n is not None else raw}"


@dataclass(frozen=True)
class Section:
    key: str
    atom_id: str
    page_index: int
    title: str
    level: int


@dataclass(frozen=True)
class Reference:
    atom_id: str
    span: tuple[int, int]
    kind: str  # section | page | footnote | external
    key: str
    status: str  # resolved | unresolved | ambiguous
    targets: tuple[str, ...] = ()  # section keys, page indexes, footnote atom ids, or (tenant, doc) ids
    reasons: tuple[str, ...] = ()


@dataclass
class XrefResult:
    sections: list[Section] = field(default_factory=list)
    references: list[Reference] = field(default_factory=list)


def _lines(rev: DocumentRevision) -> list[Atom]:
    return [a for p in rev.pages for a in sorted(p.atoms, key=lambda a: a.reading_order) if a.kind == "line"]


def resolve_xrefs(
    rev: DocumentRevision,
    collection: dict[str, list[dict[str, Any]]] | None = None,
    page_labels: dict[int, str] | None = None,
) -> XrefResult:
    """``collection`` maps an authorised document key (文号) to the documents carrying it, as given by the
    caller after its own authorisation check; nothing outside it is ever resolved."""
    out = XrefResult()
    lines = _lines(rev)
    in_table = {a.atom_id for p in rev.pages for a in p.atoms if a.kind in ("cell", "table")}
    heading_ids: set[str] = set()
    for a in lines:
        t = a.text.strip()
        if len(t) > MAX_HEADING_CHARS or a.parent_id in in_table:
            continue
        for kind, rx in HEADING:
            m = rx.match(t)
            if m:
                key = _key(kind, m.group(1))
                level = (
                    m.group(1).count(".") + 1
                    if kind == "section"
                    else {"chapter": 1, "article": 2}.get(kind, 1)
                )
                out.sections.append(Section(key, a.atom_id, a.page_index, t, level))
                heading_ids.add(a.atom_id)
                break
    by_key: dict[str, list[Section]] = {}
    for s in out.sections:
        by_key.setdefault(s.key, []).append(s)
    footnotes: dict[str, list[str]] = {}
    for a in lines:
        m = FOOTNOTE_MARK.match(a.text.strip())
        if m:
            footnotes.setdefault(m.group(0), []).append(a.atom_id)
    labels = (
        page_labels
        if page_labels is not None
        else {p.page_index: p.printed_label for p in rev.pages if p.printed_label}
    )
    n_pages = len(rev.pages)
    for a in lines:
        if a.atom_id in heading_ids:
            continue
        text = a.text
        for kind, rx in REFS:
            for m in rx.finditer(text):
                raw = next(g for g in m.groups() if g is not None)
                span = (m.start(), m.end())
                if kind == "page":
                    num = int(raw)
                    hits = [i for i, lab in labels.items() if lab == raw]
                    if hits:
                        out.references.append(
                            Reference(
                                a.atom_id,
                                span,
                                "page",
                                f"page:{raw}",
                                "resolved" if len(hits) == 1 else "ambiguous",
                                tuple(str(h) for h in hits),
                            )
                        )
                    elif 1 <= num <= n_pages:
                        out.references.append(
                            Reference(
                                a.atom_id,
                                span,
                                "page",
                                f"page:{raw}",
                                "resolved",
                                (str(num - 1),),
                                ("PRINTED_LABEL_UNKNOWN",),
                            )
                        )
                    else:
                        out.references.append(Reference(a.atom_id, span, "page", f"page:{raw}", "unresolved"))
                    continue
                key = _key(kind, raw)
                targets = by_key.get(key, [])
                status = "resolved" if len(targets) == 1 else "ambiguous" if targets else "unresolved"
                out.references.append(
                    Reference(a.atom_id, span, "section", key, status, tuple(t.atom_id for t in targets))
                )
        if a.atom_id not in {x for v in footnotes.values() for x in v}:
            for m in FOOTNOTE_MARK.finditer(text):
                mark = m.group(0)
                targets_fn = footnotes.get(mark, [])
                status = "resolved" if len(targets_fn) == 1 else "ambiguous" if targets_fn else "unresolved"
                out.references.append(
                    Reference(
                        a.atom_id,
                        (m.start(), m.end()),
                        "footnote",
                        f"footnote:{mark}",
                        status,
                        tuple(targets_fn),
                    )
                )
        for m in DOC_NO.finditer(text):
            lead = LEAD_IN.match(m.group(0))
            cut = lead.end() if lead and lead.end() < m.end() - m.start() else 0
            start = m.start() + cut
            key = (
                re.sub(r"\s+", "", m.group(0)[cut:]).replace("[", "〔").replace("]", "〕").replace("(", "〔")
            )
            key = key.replace(")", "〕").replace("（", "〔").replace("）", "〕")
            docs = (collection or {}).get(key, [])
            status = "resolved" if len(docs) == 1 else "ambiguous" if docs else "unresolved"
            reasons = () if collection is not None else ("NO_AUTHORIZED_COLLECTION",)
            out.references.append(
                Reference(
                    a.atom_id,
                    (start, m.end()),
                    "external",
                    f"docno:{key}",
                    status,
                    tuple(f"{d['tenant_id']}/{d['document_id']}" for d in docs),
                    reasons,
                )
            )
    return out
