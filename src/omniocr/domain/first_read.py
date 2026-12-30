"""Initial recognition receipts shared by the trace, batch progress and pinned workbook."""

import re
from typing import Any

CUSTOM_OCR_PATTERN = r"X_[a-z][a-z0-9_]{0,15}_[a-f0-9]{12}"
LOCAL_OCR_PATTERN = rf"^(E01|E04|E09|E10|{CUSTOM_OCR_PATTERN})$"


# Only stable categories may cross into the trace, batch list or workbook.
# Never split error strings on punctuation or return provider diagnostics.
_FAILURES = {
    "ENGINE_MEMORY_LIMIT": "memory",
    "ENGINE_TIMEOUT": "timeout",
    "ENGINE_RATE_LIMITED": "limited",
    "ENGINE_UNAVAILABLE": "unavailable",
    "ENGINE_CIRCUIT_OPEN": "unavailable",
    "ENGINE_DISABLED": "unavailable",
    "ENGINE_CONFIG_ERROR": "config",
    "ENGINE_CONTRACT_DRIFT": "config",
    "ENGINE_MALFORMED_RESPONSE": "invalid",
    "ENGINE_RESPONSE_TRUNCATED": "truncated",
    "ENGINE_CAPABILITY_UNSUPPORTED": "unsupported",
    "ENGINE_BUSINESS_ERROR": "rejected",
}


def first_read_failure(code: object) -> str | None:
    return _FAILURES.get(code) if isinstance(code, str) else None


def is_custom_ocr(engine: str) -> bool:
    return re.fullmatch(CUSTOM_OCR_PATTERN, engine) is not None


def is_local_ocr_id(engine: str) -> bool:
    return isinstance(engine, str) and re.fullmatch(LOCAL_OCR_PATTERN, engine) is not None


def _first_read_page(index: int, entries: dict[str, Any]) -> dict[str, Any]:
    readings, failed, empty = [], [], []
    reasons: dict[str, str] = {}
    lineages: set[str] = set()
    for eid, entry in entries.items():
        if not isinstance(eid, str) or not re.fullmatch(rf"E0[1-9]|E10|PDF_TEXT|{CUSTOM_OCR_PATTERN}", eid):
            continue
        if not isinstance(entry, dict) or entry.get("engine") != eid:
            continue
        if entry.get("status") == "failed" and entry.get("scope") != "mock":
            failed.append(eid)
            if reason := first_read_failure(entry.get("error")):
                reasons[eid] = reason
            continue
        if entry.get("status") != "ok" or entry.get("scope") not in ("offline_real", "authorized_live"):
            continue
        n = entry.get("observations")
        if type(n) is not int or n < 0:
            continue
        if n == 0:
            empty.append(eid)
            continue
        readings.append(eid)
        lineage = entry.get("lineage")
        if (
            eid != "PDF_TEXT"
            and isinstance(lineage, str)
            and lineage.strip() not in ("", "native_text_layer")
        ):
            lineages.add("ppocrv5" if lineage.strip() == "ppocrv5-mobile" else lineage.strip())
    return {
        "page_index": index,
        "dual": len(lineages) >= 2,
        "readings": sorted(readings),
        "failed": sorted(failed),
        **({"failure_reasons": reasons} if reasons else {}),
        "empty": sorted(empty),
    }


def _valid_first_read(engines: Any, pages: int | None) -> bool:
    if type(pages) is not int or pages < 1 or not isinstance(engines, dict) or not engines:
        return False
    return all(
        isinstance(key, str)
        and re.fullmatch(r"0|[1-9][0-9]{0,7}", key)
        and int(key) < pages
        and isinstance(entries, dict)
        for key, entries in engines.items()
    )


def first_read_coverage(engines: Any, pages: int | None) -> dict[str, Any] | None:
    """Use the inspected physical count, including pages missing from the recognition result."""
    if not _valid_first_read(engines, pages):
        return None
    counts: dict[str, int] = {}
    assert pages is not None
    failure_pages: dict[str, int] = {}
    dual = failed = empty = 0
    # Missing physical pages count once, even without a recognition entry.
    unread = affected = pages - len(engines)
    for key, entries in engines.items():
        row = _first_read_page(int(key), entries)
        for eid in row["readings"]:
            counts[eid] = counts.get(eid, 0) + 1
        for reason in sorted(set(row.get("failure_reasons", {}).values())):
            failure_pages[reason] = failure_pages.get(reason, 0) + 1
        dual += int(row["dual"])
        failed += int(bool(row["failed"]))
        empty += int(bool(row["empty"]))
        unread += int(not row["readings"])
        affected += int(bool(row["failed"] or row["empty"]) or not row["readings"])
    if not (counts or failed or empty):
        return None
    summary: dict[str, Any] = {"pages": pages, "dual_ocr_pages": dual, "engine_pages": counts}
    if failure_pages:
        summary["failure_pages"] = failure_pages
    if affected:
        summary["issues"] = {"affected": affected, "failed": failed, "empty": empty, "unread": unread}
    return summary


def first_read_pages(engines: Any, pages: int) -> list[dict[str, Any]]:
    """Expand missing rows only for one document with a verified physical page list."""
    if not _valid_first_read(engines, pages):
        return []
    return [_first_read_page(i, engines.get(str(i), {})) for i in range(pages)]


def reported_pages(engines: Any, pages: int) -> list[dict[str, Any]]:
    """Retain every physical page if the job has any real first-pass evidence."""
    rows = first_read_pages(engines, pages)
    return rows if any(row["readings"] or row["failed"] or row["empty"] for row in rows) else []
