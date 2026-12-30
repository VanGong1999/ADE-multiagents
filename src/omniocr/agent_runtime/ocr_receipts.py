"""Bind each successful OCR handoff to the rendered page and ordered candidate rows."""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from typing import Any

from omniocr.agent_runtime.handoffs import InvalidHandoff

Record = dict[str, Any]


def _digest(page: Record, engine: str, attempt: Record, rows: list[Record]) -> str:
    # The native text sidecar and any recovery image belong to this physical render.
    anchor = [
        "ocr-receipt-v1",
        page["index"],
        page["sha256"],
        page.get("text_layer_artifact_id"),
        (page.get("deskew") or {}).get("ocr_sha256"),
        engine,
        attempt.get("engine_version"),
        attempt.get("lineage"),
        attempt.get("raw_artifact_id"),
        attempt.get("observations"),
    ]
    if attempt.get("receipt_version") == 2:
        anchor[0] = "ocr-receipt-v2"
        # Port validation materializes empty arrays and converts cell tuples to lists.
        anchor.extend(
            [
                page.get("dpi"),
                page.get("width_px"),
                page.get("height_px"),
                attempt.get("scope"),
                attempt.get("invocation_id"),
                attempt.get("reused_invocation"),
                attempt.get("table_cells", []),
                attempt.get("amount_digit_alerts", []),
            ]
        )
        # Pre-merge receipts did not carry visual regions. Keep their digest
        # stable while binding any new MinerU figure and caption evidence.
        if attempt.get("visual_regions"):
            anchor.append(attempt["visual_regions"])
    state = hashlib.sha256(json.dumps(anchor, sort_keys=True).encode())
    for row in rows:
        state.update(b"\n")
        state.update(json.dumps(row, sort_keys=True, separators=(",", ":"), allow_nan=False).encode())
    return state.hexdigest()


def seal_observations(
    render: Record, engines: dict[str, dict[str, Record]], candidates: list[Record]
) -> None:
    """New writes use v2 per attempt so a retry can coexist with a legacy result."""
    for entries in engines.values():
        for attempt in entries.values():
            if attempt["status"] == "ok":
                attempt["receipt_version"] = 2
    check_observations(render, engines, candidates, producing=True)


def check_observations(
    render: Record,
    engines: dict[str, dict[str, Record]],
    candidates: list[Record],
    *,
    producing: bool = False,
) -> list[Record]:
    """Retain wire compatibility for pre-receipt attempts. Never mix a sealed set with extra rows."""
    pages = {str(p["index"]): p for p in render["pages"] if not p.get("failed")}
    groups: dict[tuple[str, str], list[Record]] = defaultdict(list)
    for row in candidates:
        groups[str(row.get("page_index")), row.get("engine_id", "")].append(row)
    output = []
    for index, entries in engines.items():
        for engine, attempt in entries.items():
            if attempt["status"] != "ok":
                continue
            rows = groups.pop((index, engine), [])
            if index not in pages or attempt["engine"] != engine:
                raise InvalidHandoff("recognize", "OCR page or engine mismatch")
            if "receipt_version" in attempt and attempt["receipt_version"] != 2:
                raise InvalidHandoff("recognize", "unknown OCR receipt")
            if not producing and not attempt.get("evidence_sha256"):
                if attempt.get("receipt_version") or any("observation_index" in row for row in rows):
                    raise InvalidHandoff("recognize", "missing OCR receipt")
                if attempt.get("observations") is not None and len(rows) != attempt["observations"]:
                    raise InvalidHandoff("recognize", "legacy OCR observation count mismatch")
                output.extend(rows)
                continue
            if len(rows) != attempt.get("observations"):
                raise InvalidHandoff("recognize", "OCR page or observation count mismatch")
            if producing:
                for ordinal, row in enumerate(rows):
                    row["observation_index"] = ordinal
            else:
                if any(type(row.get("observation_index")) is not int for row in rows):
                    raise InvalidHandoff("recognize", "missing OCR ordering")
                rows.sort(key=lambda row: row["observation_index"])
            digest = _digest(pages[index], engine, attempt, rows)
            if producing:
                attempt["evidence_sha256"] = digest
            elif attempt["evidence_sha256"] != digest:
                raise InvalidHandoff("recognize", "OCR receipt mismatch")
            output.extend(rows)
    if groups:
        raise InvalidHandoff("recognize", "observations outside successful attempts")
    return output
