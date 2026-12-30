"""Resolve custom engine aliases from first-pass receipts, never the mutable model registry."""

from typing import Any

from omniocr.domain.first_read import is_custom_ocr
from omniocr.storage.models import RevisionRow, WorkItem
from omniocr.storage.repo import Repo

Families = dict[tuple[int, str], str]
FamilyPair = tuple[Families, Families]
_CUSTOM_FAMILIES = ("glm-ocr", "hunyuan-ocr", "paddleocr-vl")


def custom_families(doc: dict[str, Any], engines: Any) -> Families:
    if not isinstance(engines, dict):
        return {}
    result: Families = {}
    invalid: set[tuple[int, str]] = set()
    for candidate in doc.get("candidates", []):
        eid = candidate["engine_id"]
        if not is_custom_ocr(eid):
            continue
        page = candidate["page_index"]
        entries = engines.get(str(page))
        receipt = entries.get(eid) if isinstance(entries, dict) else None
        if (
            not isinstance(receipt, dict)
            or receipt.get("status") != "ok"
            or receipt.get("engine") != eid
            or receipt.get("scope") != "offline_real"
            or receipt.get("lineage") not in _CUSTOM_FAMILIES
            or not receipt.get("raw_artifact_id")
            or receipt["raw_artifact_id"] != candidate.get("raw_artifact_id")
            or receipt.get("engine_version") != eid.rsplit("_", 1)[1]
            or receipt["engine_version"] != candidate.get("engine_version")
        ):
            invalid.add((page, eid))
        else:
            result[page, eid] = receipt["lineage"]
    return {k: v for k, v in result.items() if k not in invalid}


def pinned_families(repo: Repo, revision: RevisionRow) -> Families:
    doc = revision.ir["document"]
    if (
        not revision.job_id
        or doc.get("produced_by_job") != revision.job_id
        or not any(is_custom_ocr(c["engine_id"]) for c in doc.get("candidates", []))
    ):
        return {}
    stmt = (
        repo.select(WorkItem)
        .with_only_columns(WorkItem.status, WorkItem.result["engines"])
        .where(
            WorkItem.job_id == revision.job_id, WorkItem.node_id == "recognize", WorkItem.stage == "recognize"
        )
        .order_by(WorkItem.attempt.desc())
        .limit(1)
    )
    latest = repo.s.execute(stmt).first()
    if not latest or latest[0] not in ("succeeded", "partial"):
        return {}
    return custom_families(doc, latest[1])


def source_issue(page: int, left: str, right: str, families: FamilyPair | None) -> str | None:
    """Resolve model families independently of the local adapter used."""

    def family(side: int, engine: str) -> str | None:
        if is_custom_ocr(engine):
            return families[side].get((page, engine)) if families else None
        # Both local PP-OCRv5 Mobile adapters read from the same model family.
        return "ppocrv5" if engine in {"E04", "E10"} else engine

    a, b = family(0, left), family(1, right)
    if not a or not b:
        return "unknown_family"
    return "shared_family" if a == b else None
