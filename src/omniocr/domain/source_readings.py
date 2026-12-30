"""Line-level source attribution shared by review receipts and batch workbooks."""

import re
import unicodedata
from itertools import islice
from typing import Any

# Keep printed punctuation, signs and leading zeroes. A token is a reading cue,
# never an inferred amount or a claim that two fields have the same role.
PRINTED_NUMBER = re.compile(
    r"(?:[+＋−－-][^\S\r\n]{0,3})?(?:\d+(?:[.,．，]\d+)*|[.．]\d+)(?:[^\S\r\n]{0,3}[%％‰])?"
)


def number_differences(lines: list[tuple[str, str]]) -> dict[str, list[tuple[int, int]]]:
    """Compare numbers only between unambiguous source lines, never between cells and spanning rows.

    Offsets refer to original Unicode code points. A missing number has no span.
    If counts differ, mark the sequences for inspection without inventing a pairing.
    """
    if len(lines) < 2 or len({engine for engine, _ in lines}) != len(lines):
        return {}
    positions = {}
    tokens = {}
    for engine, text in lines:
        matches = list(islice(PRINTED_NUMBER.finditer(text), 257))
        if len(matches) > 256:
            return {}
        positions[engine] = [m.span() for m in matches]
        tokens[engine] = tuple(
            unicodedata.normalize("NFKC", "".join(m.group().split())).replace("−", "-") for m in matches
        )
    if len(set(tokens.values())) < 2:
        return {}
    if len({len(v) for v in tokens.values()}) > 1:
        return positions
    changed = [i for i, column in enumerate(zip(*tokens.values(), strict=True)) if len(set(column)) > 1]
    return {engine: [spans[i] for i in changed] for engine, spans in positions.items()}


def line_sources(
    doc: dict[str, Any], lines: list[dict[str, Any]]
) -> tuple[dict[str, list[dict[str, Any]]], set[str]]:
    """Keep candidate order and page boundaries. Shared boxes are context, not cell values."""
    ids = {k for line in lines for k in line.get("candidate_ids", [])}
    candidates = {
        c["candidate_id"]: c
        for c in doc.get("candidates", [])
        if c["candidate_id"] in ids and c["granularity"] == "line"
    }
    seen: set[str] = set()
    spanning: set[str] = set()
    # A second region can lie outside the selected review group.
    for page in doc["pages"]:
        for atom in page["atoms"]:
            if atom["kind"] != "line":
                continue
            for cid in set(atom.get("candidate_ids", [])):
                if cid not in candidates or candidates[cid]["page_index"] != atom["page_index"]:
                    continue
                if cid in seen:
                    spanning.add(cid)
                seen.add(cid)
    return {
        line["atom_id"]: [
            c
            for k in line.get("candidate_ids", [])
            if (c := candidates.get(k)) and c["page_index"] == line["page_index"]
        ]
        for line in lines
    }, spanning


# A script transition can delimit a printed party label even when OCR drops
# its colon. Require a standalone, multi-word company with a legal suffix.
_JOINED_COMPANY = re.compile(
    r"(甲方|乙方)((?:[A-Z][A-Za-z'-]{0,30} ){2,8}(?:Co|Ltd|Inc|LLC|Limited|Corp)\.?)"
)


def joined_company(line: str) -> re.Match[str] | None:
    if len(line) > 160 or not (match := _JOINED_COMPANY.fullmatch(line)):
        return None
    if set(match[2].lower().split()) & {
        "contact",
        "address",
        "phone",
        "email",
        "representative",
        "agent",
        "bank",
        "shall",
        "must",
        "pay",
        "signature",
        "signed",
        "by",
        "for",
        "to",
        "from",
    }:
        return None
    return match
