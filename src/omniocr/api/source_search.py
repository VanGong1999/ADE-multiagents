"""Bounded verbatim excerpts from authorized, active transcription units."""

import re
from collections.abc import Iterator
from typing import Any, Literal
from unicodedata import normalize

from pydantic import BaseModel, ConfigDict, Field, field_validator

from omniocr.domain.transcript import plain_units, transcript_atoms


class SourceQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=1, strict=True)
    offset: int = Field(default=0, ge=0, le=2147483647, strict=True)
    mode: Literal["literal", "question"] = "literal"
    query: str = Field(min_length=1, max_length=128)

    @field_validator("query")
    @classmethod
    def nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("empty query")
        return value.strip()


def _fold(value: str) -> str:
    # Preserve word and column boundaries. Do not turn "12 34" into "1234".
    return "".join(normalize("NFKC", char).casefold() for char in value)


def _excerpt(text: str, start: int, end: int, *, whole: bool = False) -> dict[str, str]:
    # Folded characters may expand. Always display the source glyphs.
    left = right = offset = 0
    for i, char in enumerate(text):
        offset += len(_fold(char))
        if offset <= start:
            left = i + 1
        if offset >= end:
            right = i + 1
            break
    if whole:
        return {"before": text[:left], "match": text[left:right], "after": text[right:]}
    return {
        "before": ("…" if left > 48 else "") + text[max(0, left - 48) : left],
        "match": text[left:right],
        "after": text[right : right + 64] + ("…" if right + 64 < len(text) else ""),
    }


# Questions select a clause family only. All returned language comes from a single
# authorized transcription unit. Never infer an obligation, duration or controlling term.
_TOPICS = {
    "payment": r"付款|付钱|支付|付清|结清|结算|货款|预付|尾款|"
    r"\b(?:pay|paid|payment|payments|payable|instalments?|installments?)\b",
    "warranty": r"保修|质保|质量保证|保固|包修|\b(?:warranties|warranty|guarantee)\b",
    "delivery": r"交付|交货|发货|供货期|到货|\b(?:deliver|delivered|delivery|shipment|shipping)\b",
    "renewal": r"续约|续签|续订|展期|自动延长|自动顺延|\brenew(?:al|ed|s)?\b",
    "termination": r"终止|解除|解约|退订|\b(?:terminat(?:e|es|ed|ion)|cancel|cancellation)\b",
    "breach": r"违约|赔偿|滞纳金|逾期责任|\b(?:breach|penalty|penalties|damages)\b",
    "dispute": r"争议|纠纷|仲裁|诉讼|管辖|法院|\b(?:disputes?|arbitration|court|jurisdiction)\b",
    "confidentiality": r"保密|泄密|商业秘密|\b(?:confidentiality|confidential|non[- ]?disclosure)\b",
}
_PATTERNS = {key: re.compile(pattern) for key, pattern in _TOPICS.items()}
_STATEMENT = re.compile(
    r"应|须|可以|不得|有权|负责|承担|按照|期为|为期|内|自|\b(?:must|shall|may|within|will|is|are)\b"
)


def _statement(text: str, folded: str) -> bool:
    return (
        len(text) <= 240
        and text.rstrip().endswith(("。", ".", "；", ";"))
        and bool(_STATEMENT.search(folded))
    )


def find_sources(
    document: dict[str, Any],
    page_count: int,
    query: str,
    offset: int = 0,
    *,
    mode: Literal["literal", "question"] = "literal",
) -> dict[str, Any]:
    needle = _fold(query)
    question = mode == "question"
    topics = [key for key, pattern in _PATTERNS.items() if pattern.search(needle)] if question else []
    topic = topics[0] if len(topics) == 1 else None
    hits: list[dict[str, Any]] = []
    statements = 0
    total = 0
    readable: set[int] = set()
    pages = {page["page_index"]: page for page in document["pages"]}

    def matches() -> Iterator[tuple[int, dict[str, Any], int, int, bool]]:
        for index in range(page_count):
            page = pages.get(index)
            if not page or page["outcome"] == "failed":
                continue
            for atom in plain_units(transcript_atoms(page["atoms"])):
                text = atom.get("text")
                if not text or not text.strip():
                    continue
                readable.add(index)
                if question and not topic:
                    continue
                folded = _fold(text)
                if topic:
                    match = _PATTERNS[topic].search(folded)
                    if match:
                        yield index, atom, *match.span(), not _statement(text, folded)
                else:
                    pos = folded.find(needle)
                    if pos >= 0:
                        yield index, atom, pos, pos + len(needle), False

    for index, atom, start, end, lead in matches():
        total += 1
        if lead:
            continue
        statements += 1
        if statements > offset and len(hits) < 12:
            hits.append(
                {
                    "page": index,
                    "atom_id": atom["atom_id"],
                    **_excerpt(atom["text"], start, end, whole=question),
                    **({"lead": False} if question else {}),
                }
            )
    # Rank full quotes ahead of possible headings. A second pass for the tail
    # keeps memory bounded independently of offset and the number of matches.
    if topic and total > max(offset, statements) and len(hits) < 12:
        skip = max(offset - statements, 0)
        for index, atom, start, end, lead in matches():
            if not lead:
                continue
            if skip:
                skip -= 1
                continue
            hits.append(
                {
                    "page": index,
                    "atom_id": atom["atom_id"],
                    "lead": True,
                    **_excerpt(atom["text"], start, end),
                }
            )
            if len(hits) == 12:
                break
    return {
        **({"topic": topic, "statements": statements} if question else {}),
        "offset": offset,
        "hits": hits,
        "total": total,
        "pages": page_count,
        "pages_with_text": len(readable),
    }
