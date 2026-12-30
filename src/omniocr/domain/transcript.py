"""Select the current transcription from a retained page revision."""

from typing import Any


def transcript_atoms(atoms: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Omit superseded fragments and their descendants while preserving source order and the raw IR."""
    removed = {a["atom_id"] for a in atoms if a.get("attributes", {}).get("superseded_by")}
    if not removed:
        return atoms
    children: dict[str, list[str]] = {}
    for atom in atoms:
        if parent := atom.get("parent_id"):
            children.setdefault(parent, []).append(atom["atom_id"])
    pending = list(removed)
    while pending:
        for child in children.get(pending.pop(), []):
            if child not in removed:
                removed.add(child)
                pending.append(child)
    return [a for a in atoms if a["atom_id"] not in removed]


def is_transcript_text(atom: dict[str, Any]) -> bool:
    """Serialized equivalent of Atom.is_text_unit. Never repeat a layout container."""
    return atom["kind"] == "line" or (
        atom["kind"] == "block" and atom.get("attributes", {}).get("text_unit") is True
    )


def plain_units(atoms: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Flatten active, authorized atoms, including verbatim provider cells only once.

    A ruled cell typically summarizes child lines. A provider cell can instead
    own its text stream span directly. Its reading_order is local to its table.
    """
    units = [a for a in atoms if is_transcript_text(a)]
    parents = {a.get("parent_id") for a in units}
    cells = [
        a
        for a in atoms
        if a["kind"] == "cell"
        and a["atom_id"] not in parents
        and a.get("attributes", {}).get("content") == "text"
        and a.get("candidate_ids")
        and a.get("text_span")
        and a.get("text")
        and a["text_span"][1] - a["text_span"][0] == len(a["text"])
    ]
    if cells:
        return sorted(units + cells, key=lambda a: (a.get("text_span") or [float("inf")])[0])
    return sorted(units, key=lambda a: a.get("reading_order") or 0)
