"""A manual correction can cite two physical lines without inventing a full literal."""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from omniocr.agent_runtime.retrieve import EvidenceQuery, retrieve
from omniocr.domain.evidence import EvidenceRef
from omniocr.domain.geometry import BBox
from omniocr.extraction.contract_price import gross_tax_mismatch, written_first_pair
from omniocr.extraction.grounding import fold_brackets
from omniocr.extraction.grouped_price import split_comparison, wrapped_rows
from omniocr.repair.price_band import explicit_total_cue
from omniocr.storage.models import EvidenceReceiptRow


@dataclass(frozen=True)
class AmountPair:
    view: dict[str, Any]
    figures: list[dict[str, Any]]
    words: dict[str, Any]
    digest: str


def _box(line: dict[str, Any]) -> BBox:
    xs, ys = zip(*line["polygon"], strict=True)
    return BBox(xmin=min(xs), ymin=min(ys), xmax=max(xs), ymax=max(ys))


def _cite(bundle: dict[str, Any], line: dict[str, Any], literal: str, offset: int) -> dict[str, Any]:
    doc = bundle["document"]
    start, end = line["text_span"]
    page = line["page_index"]
    if (
        not 0 <= start < end <= len(doc["text"])
        or doc["text"][start:end] != line["text"]
        or not literal
        or offset < 0
        or line["text"][offset : offset + len(literal)] != literal
        or not bundle["page_artifacts"].get(str(page))
    ):
        raise ValueError("stale amount text")
    return EvidenceRef(
        document_id=doc["document_id"],
        revision=doc["revision"],
        page_index=page,
        atom_id=line["atom_id"],
        source_sha256=doc["source_sha256"],
        candidate_id=None,
        artifact_id=bundle["page_artifacts"][str(page)],
        transform_chain_id=None,
        text_span=(start + offset, start + offset + len(literal)),
        text_stream_id=doc["text_stream_id"],
        polygon=line["polygon"],
        granularity="line",
        localization=line["localization"],
        error_bound_px=line.get("error_bound_px"),
    ).model_dump(mode="json")


def _reading(text: str) -> str:
    # Width and spaces between Han characters may differ. Never collapse a gap in a figure.
    return re.sub(r"(?<=[一-鿿])\s+(?=[一-鿿])", "", fold_brackets(text.strip())).translate(
        str.maketrans("¥，．：", "￥,.:")
    )


def _engines(
    doc: dict[str, Any], first: dict[str, Any], second: dict[str, Any]
) -> tuple[list[str], list[list[Any]]]:
    """Require an actual full reading of each line by at least one common engine."""
    wanted = set(first["candidate_ids"] + second["candidate_ids"])
    candidates = {c["candidate_id"]: c for c in doc["candidates"] if c["candidate_id"] in wanted}
    sources = []
    observations = []
    for line in (first, second):
        engines = set()
        for key in line["candidate_ids"]:
            cand = candidates[key]
            if (
                cand["page_index"] != line["page_index"]
                or cand["granularity"] != "line"
                or cand["localization"] != "native"
                or _reading(cand["text"]) != _reading(line["text"])
                or not cand.get("attempt_id")
                or not cand.get("raw_artifact_id")
                or not cand.get("polygon")
                or _box(cand).iou(_box(line)) < 0.5
                or cand.get("repair_accepted") is False
            ):
                return [], []
            identity = (
                cand["engine_id"],
                cand.get("engine_version"),
                cand["attempt_id"],
                cand["raw_artifact_id"],
            )
            engines.add(identity)
            observations.append([key, identity, cand["text"], cand["polygon"]])
        sources.append(engines)
    return sorted({x[0] for x in sources[0] & sources[1]}), observations


def _plain_pair(first: str, second: str) -> dict[str, str] | None:
    """Only a closed tax-inclusive clause with intact digits and exact matching capitals."""
    pair = wrapped_rows(first, second)
    if not pair or pair["status"] != "match":
        return None
    # Do not discard a qualifier, net price or next sentence to obtain a match.
    if not re.search(r"）（含税）[。]?$", fold_brackets(second.rstrip())):
        return None
    left, right = pair["digits"].split("\n")
    return {**pair, "head": first.rstrip()[-len(left) - 1 :], "tail": right}


def _confirmed_origins(
    doc: dict[str, Any],
    rows: tuple[dict[str, Any], dict[str, Any]],
    engines: list[str],
    bands: list[dict[str, Any]],
) -> str | None:
    """For ungrouped figures require native PDF text or two page engines plus a bound crop."""
    native = engines == ["PDF_TEXT"] and not bands
    if not native and (
        engines != ["E09", "E10"]
        or len(bands) != 1
        or bands[0].get("engine") != "E10"
        or bands[0]["page_index"] != rows[0]["page_index"]
    ):
        return None
    ids = [key for row in rows for key in row["candidate_ids"]]
    if len(ids) != len(set(ids)) or len(ids) != 2 * len(engines):
        return None
    uses = Counter(
        k
        for page in doc["pages"]
        for line in page["atoms"]
        if line["kind"] == "line"
        for k in line.get("candidate_ids", [])
    )
    candidates = [c for c in doc["candidates"] if c["candidate_id"] in ids]
    if (
        any(uses[k] != 1 for k in ids)
        or len(candidates) != len(ids)
        or any(c.get("repair_accepted") is not None for c in candidates)
    ):
        return None
    if not native:
        if any(len({c[field] for c in candidates}) != 2 for field in ("attempt_id", "raw_artifact_id")):
            return None
        if set(ids).intersection(bands[0].get("candidate_ids", ())):
            return None
    return "native" if native else "cross_checked"


def amount_pair(bundle: dict[str, Any], ids: list[str], band_digest: str | None) -> AmountPair | None:
    """Resolve both printed figure spans and the written amount on a single gross clause."""
    if len(ids) != 2 or ids[0] == ids[1] or bundle.get("split"):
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
        lines = [
            a
            for p in doc["pages"]
            for a in sorted(p["atoms"], key=lambda x: (x["reading_order"], x["atom_id"]))
            if a["kind"] == "line"
        ]
        i = next(i for i, a in enumerate(lines) if a["atom_id"] == ids[0])
        first, second = lines[i], lines[i + 1]
        if (
            second["atom_id"] != ids[1]
            or first["page_index"] != second["page_index"]
            or not first["parent_id"]
            or first["parent_id"] != second["parent_id"]
            or first["reading_order"] >= second["reading_order"]
            or first["text_span"][1] > second["text_span"][0]
            or any(a["localization"] != "native" or a["granularity"] != "line" for a in (first, second))
        ):
            return None
        upper, lower = _box(first), _box(second)
        height = min(upper.ymax - upper.ymin, lower.ymax - lower.ymin)
        width = min(upper.xmax - upper.xmin, lower.xmax - lower.xmin)
        if (
            min(height, width) <= 0
            or not -0.2 * height <= lower.ymin - upper.ymax <= 2 * height
            or min(upper.xmax, lower.xmax) - max(upper.xmin, lower.xmin) < width / 2
        ):
            return None
        a, b = first["text"], second["text"]
        pair = split_comparison(a, b)
        ungrouped = pair is None
        if ungrouped:
            pair = _plain_pair(a, b)
        if not pair or pair["status"] != "match" or not explicit_total_cue(a) or a.count(pair["words"]) != 1:
            return None
        # Do not pick among competing totals or use a partial tax calculation as confirmation.
        if any(other is not first and explicit_total_cue(other["text"]) for other in lines):
            return None
        complete = fold_brackets(a.rstrip() + b.lstrip())
        if not written_first_pair(complete) or gross_tax_mismatch(complete, pair["computed"]):
            return None
        engines, observations = _engines(doc, first, second)
        if not engines:
            return None
        bands = bundle.get("repair", {}).get("price_bands", [])
        if bands and (len(bands) != 1 or not band_digest or bands[0]["atom_id"] != ids[0]):
            return None
        source = _confirmed_origins(doc, (first, second), engines, bands) if ungrouped else None
        if ungrouped and not source:
            return None
        head, tail = pair["head"], pair["tail"]
        value = format(
            Decimal((head[1:] + tail).replace("，", "").replace(",", "").replace("．", ".")), ".2f"
        )
        if value != pair["computed"] or not a.rstrip().endswith(head) or not b.lstrip().startswith(tail):
            return None
        refs = [
            _cite(bundle, first, head, len(a.rstrip()) - len(head)),
            _cite(bundle, second, tail, len(b) - len(b.lstrip())),
        ]
        words = _cite(bundle, first, pair["words"], a.index(pair["words"]))
        view = {
            "head": head,
            "tail": tail,
            "words": pair["words"],
            "value": value,
            "atoms": ids,
            "engines": engines,
            **({"verification": source} if source else {}),
        }
        binding = [
            "review-amount-pair-v1",
            view,
            refs,
            words,
            observations,
            band_digest,
            bands,
            [[line["text"], line["parent_id"], line["candidate_ids"]] for line in (first, second)],
        ]
        digest = hashlib.sha256(json.dumps(binding, sort_keys=True, allow_nan=False).encode()).hexdigest()
        return AmountPair(view, refs, words, digest)
    except (KeyError, ValueError, TypeError, IndexError, StopIteration):
        return None


def selected_amount(
    bundle: dict[str, Any],
    receipt: EvidenceReceiptRow | None,
    value: str | None,
    *,
    pages: set[int] | None = None,
) -> AmountPair | None:
    if (
        not receipt
        or receipt.purged_at
        or receipt.coverage.get("selection_version") != 2
        or not receipt.coverage.get("complete")
    ):
        return None
    ids = receipt.coverage.get("required", [])
    if not isinstance(ids, list) or len(ids) != 2 or not all(isinstance(k, str) for k in ids):
        return None
    observed = retrieve(bundle, EvidenceQuery(required=ids), allowed_pages=pages)
    if (
        not observed.coverage["complete"]
        or observed.handles() != receipt.handles
        or [hit.atom_id for hit in observed.hits] != ids
    ):
        return None
    proof = amount_pair(bundle, ids, receipt.coverage.get("price_band_digest"))
    return proof if proof and proof.digest == receipt.digest and proof.view["value"] == value else None


def band_agrees(band: dict[str, Any] | None, pair: AmountPair | None) -> bool:
    if not pair:
        return False
    if pair.view.get("verification") == "native":
        return not band
    if pair.view.get("verification") == "cross_checked":
        return bool(band and _wrapped_agreement(band, pair.view))
    if not band:
        return True
    if band.get("comparison_rows"):
        # Review-only readings may have unclear currency, words or separators.
        return False
    first = band.get("first_read", {})
    needs_first = band.get("engine") == "E02" or (
        "E09" in pair.view["engines"] and band.get("engine") == "E10"
    )
    if needs_first and (
        first.get("start_atom") != pair.view["atoms"][0]
        or first.get("atom_id") != pair.view["atoms"][1]
        or first.get("words_status") != "match"
    ):
        return False
    return bool(
        band.get("role") == "gross"
        and band.get("status") == "match"
        and band.get("computed") == pair.view["value"]
        and band.get("tax_status") != "mismatch"
        and (
            not first
            or (
                first.get("status") == "match"
                and first.get("words_status") != "mismatch"
                and not first.get("uncertain_marker")
                and not first.get("section_status")
            )
        )
    )


def _wrapped_agreement(band: dict[str, Any], view: dict[str, Any]) -> bool:
    """A regional read cannot outvote either original line or change the decimal boundary."""
    from omniocr.extraction.cny import financial_amount

    matrix = band.get("comparison_rows") or {}
    rows = matrix.get("readings", [])
    first = band.get("first_read") or {}
    digits = view["head"][1:] + "\n" + view["tail"]
    if (
        band.get("engine") != "E10"
        or band.get("role") != "gross"
        or band.get("status") != "match"
        or band.get("digit_layout") != "wrapped"
        or band.get("tax_status") == "mismatch"
        or band.get("computed") != view["value"]
        or _reading(band.get("digits", "")) != _reading(digits)
        or matrix.get("atom_id") != view["atoms"][1]
        or matrix.get("status") != "same_digits"
        or [(r.get("engine"), bool(r.get("regional"))) for r in rows]
        != [("E09", False), ("E10", False), ("E10", True)]
        or (
            first
            and (
                first.get("status") != "match"
                or first.get("words_status") != "match"
                or first.get("uncertain_marker")
                or first.get("section_status")
            )
        )
    ):
        return False
    return all(
        row.get("symbol") in {"¥", "￥"}
        and _reading(row.get("digits", "")) == _reading(digits)
        and not any(
            row.get(k)
            for k in (
                "prefix_missing",
                "tax_boundary",
                "damaged_label",
                "extra_bracket",
                "section_unclear",
                "ambiguous",
                "marker_unclear",
                "words_conflict",
                "words_unreadable",
            )
        )
        and financial_amount(row.get("words", "")) == view["value"]
        for row in rows
    )


def page_sources(doc: dict[str, Any], first: dict[str, Any], second: dict[str, Any]) -> list[str]:
    """List complete, directly observed page readings. Never count a regional retry as a source."""
    try:
        ids = first["candidate_ids"] + second["candidate_ids"]
        if not ids or len(ids) != len(set(ids)):
            return []
        keys = set(ids)
        candidates = [c for c in doc["candidates"] if c["candidate_id"] in keys]
        if len(candidates) != len(ids) or any(c.get("repair_accepted") is not None for c in candidates):
            return []
        engines, _ = _engines({"candidates": candidates}, first, second)
        return [engine for engine in engines if engine in ("E09", "E10", "PDF_TEXT")]
    except (ValueError, IndexError, KeyError, TypeError):
        return []
