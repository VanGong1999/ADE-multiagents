"""Party labels belong to the original number reading, never to the review decision."""

import re
from collections import defaultdict
from typing import Any, TypedDict

from omniocr.domain.transcript import transcript_atoms

_LABEL = re.compile(r"\s*([甲乙]方合同(?:编号|号)|合同编号（[甲乙]方）|合同编号\([甲乙]方\))\s*[:：]\s*")


class NumberSource(TypedDict):
    party: str
    label: str
    raw: str
    page_index: int


def number_sources(bundle: dict[str, Any], field: dict[str, Any]) -> dict[str, NumberSource]:
    """Bind a label only to an exact, standalone cited line in the selected revision."""
    if not re.fullmatch(r"(?:records\[\d+\]\.)?contract_no", field["name"]):
        return {}
    review = field.get("review") or {}
    raw = review.get("source_raw", field.get("raw"))
    refs = [(raw, ev) for ev in review.get("source_evidence", field.get("evidence", []))]
    refs.extend(
        (a.get("raw"), a["citation"])
        for a in field.get("alternatives", [])
        if a.get("citation") and a["citation"].get("atom_id") == a.get("atom_id")
    )
    wanted: dict[int, list[tuple[str, dict[str, Any]]]] = defaultdict(list)
    for value, ref in refs:
        if value and len(value) <= 96 and not re.search(r"[:：;；\r\n]", value) and ref.get("text_span"):
            wanted[ref["page_index"]].append((value, ref))
    doc = bundle["document"]
    out: dict[str, NumberSource] = {}
    for page in doc["pages"]:
        i = page.get("page_index")
        if i not in wanted or page.get("outcome") != "ok":
            continue
        image = bundle.get("page_artifacts", {}).get(str(i))
        if not image or image != page.get("render_artifact_id"):
            continue
        atoms = {a["atom_id"]: a for a in transcript_atoms(page["atoms"]) if a["kind"] == "line"}
        for value, ref in wanted[i]:
            atom = atoms.get(ref["atom_id"])
            if (
                not atom
                or atom["page_index"] != i
                or ref.get("artifact_id") != image
                or ref.get("document_id") != doc["document_id"]
                or ref.get("revision") != doc["revision"]
                or ref.get("source_sha256") != doc["source_sha256"]
                or ref.get("text_stream_id") != doc["text_stream_id"]
                or ref.get("candidate_id") not in atom.get("candidate_ids", [])
                or atom.get("localization") not in ("native", "aligned")
                or not atom.get("text_span")
                or not atom.get("polygon")
                or ref.get("polygon") != atom["polygon"]
                or ref.get("localization") not in ("native", "aligned")
            ):
                continue
            start, end = atom["text_span"]
            left, right = ref["text_span"]
            line = atom["text"]
            if not (
                0 <= start <= left < right <= end <= len(doc["text"])
                and doc["text"][start:end] == line
                and doc["text"][left:right] == value
                and not line[right - start :].strip()
            ):
                continue
            if match := _LABEL.fullmatch(line[: left - start]):
                label = match[1]
                out[ref["atom_id"]] = {
                    "party": "party_a" if "甲方" in label else "party_b",
                    "label": label,
                    "raw": value,
                    "page_index": i,
                }
    return out
