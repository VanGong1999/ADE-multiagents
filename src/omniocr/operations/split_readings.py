"""Check the original line and every measured word before comparing a split table row."""

from collections import defaultdict
from typing import Any

from omniocr.grounding.tables import TOLERANCE_PX

Atom = dict[str, Any]
Box = tuple[float, float, float, float]


def _box(atom: Atom) -> Box | None:
    if not atom.get("polygon"):
        return None
    xs, ys = zip(*atom["polygon"], strict=True)
    bounds = min(xs), min(ys), max(xs), max(ys)
    return bounds if bounds[0] < bounds[2] and bounds[1] < bounds[3] else None


def _contains(outer: Box | None, inner: Box | None) -> bool:
    if not outer or not inner:
        return False
    return all(
        outer[i] - TOLERANCE_PX <= inner[i] and inner[i + 2] <= outer[i + 2] + TOLERANCE_PX for i in (0, 1)
    )


def _same_row(line: Box | None, part: Box | None) -> bool:
    # Tesseract can estimate a shorter line height than its individual
    # glyphs. Require real vertical overlap, not a neighbouring row.
    if not line or not part:
        return False
    overlap = min(line[3], part[3]) - max(line[1], part[1])
    return (
        line[0] - TOLERANCE_PX <= part[0]
        and part[2] <= line[2] + TOLERANCE_PX
        and line[1] <= (part[1] + part[3]) / 2 <= line[3]
        and 2 * overlap >= part[3] - part[1]
    )


def _covers(text: str, start: int, parts: list[Atom]) -> bool:
    cursor = 0
    for part in parts:
        if not part.get("text_span") or not part.get("text"):
            return False
        lo, hi = part["text_span"]
        lo -= start
        hi -= start
        if not cursor <= lo < hi <= len(text) or text[cursor:lo].strip() or text[lo:hi] != part["text"]:
            return False
        cursor = hi
    return not text[cursor:].strip()


def _verified(
    original: Atom,
    segments: list[Atom],
    children: dict[str, list[Atom]],
    atoms: dict[str, Atom],
    candidates: dict[str, Atom],
    page: int,
) -> bool:
    if (
        len(segments) < 2
        or len({s["attributes"]["split_from"] for s in segments}) != 1
        or original.get("page_index") != page
        or original.get("granularity") != "line"
        or original.get("localization") != "native"
        or not original.get("text")
    ):
        return False
    provenance = ("engine_id", "engine_version", "attempt_id", "raw_artifact_id", "page_index")
    if not all(original.get(k) for k in provenance[:-1]):
        return False
    segments.sort(key=lambda a: (a.get("text_span") or [-1])[0])
    if not segments[0].get("text_span") or not _covers(
        original["text"], segments[0]["text_span"][0], segments
    ):
        return False
    used = set()
    homes = set()
    table_id = None
    for part in segments:
        cell = atoms.get(part.get("parent_id", ""), {})
        table = atoms.get(cell.get("parent_id", ""), {})
        if (
            cell.get("kind") != "cell"
            or cell["atom_id"] in homes
            or cell.get("attributes", {}).get("content") != "text"
            or table.get("kind") != "table"
            or table.get("attributes", {}).get("source") != "cv_ruled_tables"
            or table_id not in (None, table["atom_id"])
            or part.get("localization") != "native"
            or not _contains(_box(cell), _box(part))
            or not _same_row(_box(original), _box(part))
        ):
            return False
        homes.add(cell["atom_id"])
        table_id = table["atom_id"]
        words = sorted(children.get(part["atom_id"], []), key=lambda a: (a.get("text_span") or [-1])[0])
        if not words or not _covers(part["text"], part["text_span"][0], words):
            return False
        for word in words:
            ids = word.get("candidate_ids", [])
            if len(ids) != 1 or ids[0] in used:
                return False
            used.add(ids[0])
            candidate = candidates.get(ids[0], {})
            if (
                candidate.get("granularity") != "word"
                or candidate.get("text") != word["text"]
                or candidate.get("localization") != "native"
                or word.get("localization") != "native"
                or candidate.get("polygon") != word.get("polygon")
                or not _contains(_box(part), _box(word))
                or not _contains(_box(cell), _box(word))
                or any(candidate.get(k) != original[k] for k in provenance)
            ):
                return False
    return True


def verified_splits(
    active: list[Atom], units: list[Atom], candidates: dict[str, Atom], page: int
) -> set[str]:
    groups: dict[str, list[Atom]] = defaultdict(list)
    for line in units:
        attrs = line.get("attributes", {})
        ids = line.get("candidate_ids", [])
        if (
            line["kind"] == "line"
            and attrs.get("split_by") == "word_boxes"
            and attrs.get("split_from")
            and len(ids) == 1
        ):
            groups[ids[0]].append(line)
    if not groups:
        return set()
    atoms = {a["atom_id"]: a for a in active}
    children: dict[str, list[Atom]] = defaultdict(list)
    for a in active:
        if a["kind"] == "word" and a.get("parent_id"):
            children[a["parent_id"]].append(a)
    return {
        line["atom_id"]
        for cid, parts in groups.items()
        if _verified(candidates.get(cid, {}), parts, children, atoms, candidates, page)
        for line in parts
    }
