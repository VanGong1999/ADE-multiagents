"""Bind an intact printed amount to both page observations and a verified crop.

The crop checks the uppercase spelling. The only numeric citation comes from
the original page. A reviewer must explicitly request the two source lines.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any

from omniocr.agent_runtime.retrieve import EvidenceQuery, retrieve
from omniocr.extraction.cny import financial_amount
from omniocr.extraction.grounding import fold_brackets
from omniocr.repair.price_band import explicit_total_cue
from omniocr.review.amount_pair import _cite
from omniocr.review.gross_readings import gross_sample
from omniocr.storage.models import EvidenceReceiptRow


@dataclass(frozen=True)
class GrossSelection:
    view: dict[str, Any]
    citation: dict[str, Any]
    clause: dict[str, Any]
    digest: str


def _decimal(literal: str) -> str | None:
    if not re.fullmatch(
        r"(?:[1-9][0-9]{0,2}(?:[,，][0-9]{3}){1,3}|[1-9][0-9]{0,11}|0)[.．][0-9]{2}", literal
    ):
        return None
    return literal.replace(",", "").replace("，", "").replace("．", ".")


def _end_of_gross(line: str) -> bool:
    # Do not strip a numeric breakdown, a rate, or an unrecognized continuation.
    # The gross reading may end at a new, explicitly labelled net spelling.
    return bool(
        re.search(
            r"）（含税）(?:[。.]?|[，,]其中[，,]?不含税(?:价格?|价款|金额)?(?:为|[：:])?"
            r"(?:人民币)?(?:（大写）)?[_＿]{0,12}[零壹贰叁肆伍陆柒捌玖][零壹贰叁肆伍陆柒捌玖拾佰仟万亿圆元整正角分]{0,40})$",
            "".join(fold_brackets(line).split()),
        )
    )


def corroborated(matrix: dict[str, Any], band: dict[str, Any], lines: list[str]) -> bool:
    """A repeated mobile reading is not an independent vote. Require the other engine too."""
    rows = matrix["readings"]
    if (
        matrix["status"] != "same_digits"
        or not 1 <= matrix["crop_line"] <= len(lines)
        or not _end_of_gross(lines[matrix["crop_line"] - 1])
        or [(r["engine"], bool(r.get("regional"))) for r in rows]
        != [("E09", False), ("E10", False), ("E10", True)]
        or band.get("role") != "gross"
        or band.get("status") != "match"
        or band.get("tax_status") == "mismatch"
        or band.get("digit_layout")
        or any(
            r.get(k)
            for r in rows
            for k in (
                "section_unclear",
                "tax_boundary",
                "damaged_label",
                "extra_bracket",
                "ambiguous",
                "marker_unclear",
                "words_conflict",
            )
        )
        or rows[-1]["words_unreadable"]
        or band.get("first_read", {}).get("status", "match") != "match"
        or band.get("first_read", {}).get("uncertain_marker")
        or band.get("first_read", {}).get("section_status")
        or band.get("first_read", {}).get("words_status") == "mismatch"
    ):
        return False
    value = _decimal(band["digits"])
    if (
        not value
        or value == "0.00"
        or band["computed"] != value
        or financial_amount(rows[-1]["words"]) != value
    ):
        return False
    # The regional verification must concern these exact figures, not a second number in the ROI.
    if rows[-1]["digits"] != band["digits"] or any(_decimal(row["digits"]) != value for row in rows):
        return False
    return not re.search(
        r"另付|价外|暂定|保证金|尾款|定金|单价|首期|每期|分期|预付|折扣|美元|港币|日元|欧元|[€$£]",
        "".join("".join(lines).split()),
    )


def gross_selection(bundle: dict[str, Any], ids: list[str], band_digest: str | None) -> GrossSelection | None:
    """Rebuild a proof from a verified band digest and the unchanged, selected page rows."""
    bands = bundle.get("repair", {}).get("price_bands", [])
    if (
        not band_digest
        or len(ids) != 2
        or ids[0] == ids[1]
        or bundle.get("split")
        or len(bands) != 1
        or bands[0].get("engine") != "E10"
        or bands[0]["atom_id"] != ids[0]
    ):
        return None
    field = next((f for f in bundle["fields"] if f["name"] == "amount"), None)
    if (
        not field
        or field.get("unit") != "CNY"
        or field.get("type") != "number"
        or not field.get("critical")
        or field.get("evidence")
        or field.get("alternatives")
        or field.get("disposition") != "missing"
    ):
        return None
    doc = bundle["document"]
    try:
        lines = [a for p in doc["pages"] for a in p["atoms"] if a["kind"] == "line"]
        headings = [a for a in lines if explicit_total_cue(a["text"])]
        if len(headings) != 1 or headings[0]["atom_id"] != ids[0]:
            return None
        first = headings[0]
        page = bands[0]["page_index"]
        ordered = sorted(
            (a for a in lines if a["page_index"] == page), key=lambda a: (a["reading_order"], a["atom_id"])
        )
        second = ordered[ordered.index(first) + 1]
        if (
            second["atom_id"] != ids[1]
            or not first["parent_id"]
            or second["parent_id"] != first["parent_id"]
            or first["reading_order"] >= second["reading_order"]
            or first["text_span"][1] > second["text_span"][0]
            or any(a["localization"] != "native" or a["granularity"] != "line" for a in (first, second))
        ):
            return None
        source = gross_sample([first["text"], second["text"]])
        if not source or source.symbol not in {"￥", "¥"} or not (value := _decimal(source.digits)):
            return None
        text = second["text"]
        if text.count(source.digits) != 1 or source.symbol + source.digits not in text:
            return None
        if source.display("page")["words_conflict"] or not _end_of_gross(text):
            return None
        # Every candidate of either source line must be accounted for.
        keys = [key for a in (first, second) for key in a["candidate_ids"]]
        if len(keys) != 4 or len(set(keys)) != 4:
            return None
        observations = [c for c in doc["candidates"] if c["candidate_id"] in keys]
        pool = {c["candidate_id"]: c for c in observations}
        if len(observations) != 4 or len(pool) != 4:
            return None
        for row in (first, second):
            candidates = [pool[k] for k in row["candidate_ids"]]
            if row is second and not all(_end_of_gross(c["text"]) for c in candidates):
                return None
            if {c["engine_id"] for c in candidates} != {"E09", "E10"} or not any(
                c["text"] == row["text"] for c in candidates
            ):
                return None
        for engine in ("E09", "E10"):
            observed = gross_sample(
                [
                    next(pool[k]["text"] for k in row["candidate_ids"] if pool[k]["engine_id"] == engine)
                    for row in (first, second)
                ]
            )
            if (
                not observed
                or observed.lead != source.lead
                or observed.symbol not in {"￥", "¥"}
                or _decimal(observed.digits) != value
                or observed.display(engine)["words_conflict"]
            ):
                return None
        citation = _cite(bundle, second, source.digits, text.index(source.digits))
        label = _cite(bundle, first, first["text"], 0)
        view = {"atoms": ids, "raw": source.digits, "value": value}
        pins = ["gross-selection-v1", view, citation, label, first, second, observations, bands, band_digest]
        digest = hashlib.sha256(json.dumps(pins, sort_keys=True, allow_nan=False).encode()).hexdigest()
        return GrossSelection(view, citation, label, digest)
    except (KeyError, ValueError, TypeError, IndexError, StopIteration):
        return None


def selected_gross(
    bundle: dict[str, Any], receipt: EvidenceReceiptRow, value: str | None, *, pages: set[int] | None = None
) -> GrossSelection | None:
    ids = receipt.coverage.get("required")
    if (
        receipt.purged_at
        or receipt.coverage.get("selection_version") != 3
        or not receipt.coverage.get("complete")
        or not isinstance(ids, list)
        or len(ids) != 2
        or not all(isinstance(i, str) for i in ids)
    ):
        return None
    observed = retrieve(bundle, EvidenceQuery(required=ids), allowed_pages=pages)
    if (
        not observed.coverage["complete"]
        or observed.handles() != receipt.handles
        or [h.atom_id for h in observed.hits] != ids
    ):
        return None
    proof = gross_selection(bundle, ids, receipt.coverage.get("price_band_digest"))
    return proof if proof and proof.digest == receipt.digest and proof.view["value"] == value else None
