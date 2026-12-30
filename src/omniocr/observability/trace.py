"""Sanitized process trace (FR-31.1).

The trace observes typed state, inputs *by reference*, effects and budgets: job / plan / node / attempt /
invocation, versions, context-manifest digests, budget, queue and run timing, retries, denials and risk
reasons. It never carries OCR text, prompts, model reasoning, credentials or raw payloads: event
payloads pass a key allowlist, free-text reasons are reduced to their code prefix, and anything that
looks like a secret is redacted. The summary view (``jobs:read``) omits per-call detail; the operator
view (``trace:read``) adds tool calls, invocations and manifest digests."""

from __future__ import annotations

import contextlib
import re
from collections import Counter
from collections.abc import Sequence
from graphlib import CycleError, TopologicalSorter
from typing import Any, Literal, get_args

from pydantic import TypeAdapter
from sqlalchemy import case, literal, select
from sqlalchemy.orm import Session

from omniocr.agent_runtime.context import DOCUMENT_DERIVED
from omniocr.agent_runtime.handoffs import (
    ContractCoverage,
    GapCoverage,
    PageAnalysis,
    ReadGaps,
    RegionalBand,
    RegionalStop,
    RepairLimits,
    RepairOut,
    SigningBand,
)
from omniocr.agent_runtime.planner import PlanRevision
from omniocr.agent_runtime.specs import AGENTS, STAGE_SEQUENCE
from omniocr.agent_runtime.stops import stop_reason
from omniocr.domain.first_read import first_read_coverage, is_custom_ocr, reported_pages
from omniocr.domain.states import NodeStatus
from omniocr.egress.secrets import looks_secret
from omniocr.engines.base import TRANSIENT
from omniocr.observability.denials import verified_stops
from omniocr.storage.models import (
    BudgetEntry,
    ContextManifestRow,
    Invocation,
    Job,
    JobEvent,
    PlanRevisionRow,
    ToolCall,
    WorkItem,
)

Detail = Literal["summary", "operator"]
EVENT_KEYS = frozenset(
    {
        "node_id",
        "attempt",
        "error_code",
        "code",
        "epoch",
        "status",
        "from",
        "to",
        "revision",
        "page",
        "reason",
    }
)
_CODE = re.compile(r"^[A-Za-z0-9_.:\-@#]{1,120}$")


def code_only(v: Any) -> str | None:
    """Keep machine codes (e.g. ``UNKNOWN_DELIVERY:inv_x``); anything with prose or payload is dropped."""
    if v is None:
        return None
    s = str(v)
    if looks_secret(s):
        return "[REDACTED]"
    return s if _CODE.fullmatch(s) else "[DROPPED]"


def _context_summary(manifest: dict[str, Any]) -> dict[str, Any] | None:
    """Operator-only counts. Never include the wire, locators or checkpoint contents."""
    assembly = manifest.get("assembly")
    if not isinstance(assembly, dict):
        return None

    def count(value: Any) -> int | None:
        return value if type(value) is int and value >= 0 else None

    def lengths(section: Any, keys: tuple[str, ...]) -> dict[str, int | None] | None:
        if not isinstance(section, dict):
            return None
        return {k: len(section[k]) if isinstance(section.get(k), list) else None for k in keys}

    usage = assembly.get("usage") or {}
    limits = manifest.get("budget_limits") or {}
    axes = ("tokens_upper_bound", "images", "image_bytes", "request_bytes")
    kinds: dict[str, int] = {}
    for ref in manifest.get("materialized", []):
        k = ref.get("kind")
        name = k if k in DOCUMENT_DERIVED else "other"
        kinds[name] = kinds.get(name, 0) + 1
    resume = manifest.get("resume")
    restoration = lengths(resume, ("restored", "missing", "not_rehydratable"))
    if restoration is not None and isinstance(resume, dict):
        restoration["from_attempt"] = count(resume.get("from_attempt"))
    return {
        "kinds": kinds,
        "usage": {k: count(usage.get(k)) for k in axes},
        "limits": {k: count(limits.get("tokens" if k == "tokens_upper_bound" else k)) for k in axes},
        "checkpoint": lengths(manifest.get("checkpoint"), ("kept", "pointers")),
        "resume": restoration,
    }


def _event(e: JobEvent) -> dict[str, Any]:
    payload = e.payload or {}
    kept = {k: (code_only(v) if isinstance(v, str) else v) for k, v in payload.items() if k in EVENT_KEYS}
    kept = {k: v for k, v in kept.items() if isinstance(v, (str, int, float, bool)) or v is None}
    dropped = len(payload) - len(kept)
    out: dict[str, Any] = {"seq": e.seq, "kind": e.kind, "at": e.created_at.isoformat(), **kept}
    if dropped:
        out["dropped_keys"] = dropped
    return out


def _ms(a: Any, b: Any) -> int | None:
    if a is None or b is None or b < a:
        return None
    return int((b - a).total_seconds() * 1000)


def ordered_job_items(s: Session, job_id: str) -> list[WorkItem]:
    """Present attempts in dependency order, including successor work that gates downstream nodes."""
    query = select(WorkItem).where(WorkItem.job_id == job_id).order_by(WorkItem.created_at, WorkItem.id)
    items = list(s.scalars(query))
    successors: dict[str, list[str]] = {}
    for item in items:
        parent = (item.payload or {}).get("successor_of")
        if parent:
            successors.setdefault(parent, []).append(item.node_id)
    graph: TopologicalSorter[str] = TopologicalSorter()
    for item in items:
        deps = item.depends_on or []
        graph.add(item.node_id, *deps)
        for dep in deps:
            if dep != (item.payload or {}).get("successor_of"):
                graph.add(item.node_id, *successors.get(dep, []))
    try:
        rank = {node: i for i, node in enumerate(graph.static_order())}
    except CycleError:
        return items  # Keep historical work inspectable when its recorded graph is inconsistent.
    return sorted(items, key=lambda item: (rank[item.node_id], item.attempt))


def job_progress(
    s: Session,
    tenant_id: str,
    job_ids: list[str],
    *,
    include_steps: bool = False,
    include_comparison: bool = False,
) -> dict[str, dict[str, Any]]:
    """Summarize the latest attempt per node for an authorized list page."""
    compare = include_steps and include_comparison
    starts: dict[tuple[str, str, int], Any] = {}
    if include_steps:
        events = s.execute(
            select(JobEvent.job_id, JobEvent.payload, JobEvent.created_at)
            .where(
                JobEvent.tenant_id == tenant_id, JobEvent.job_id.in_(job_ids), JobEvent.kind == "node.started"
            )
            .order_by(JobEvent.job_id, JobEvent.seq)
        )
        for jid, event, at in events:
            if (
                isinstance(event, dict)
                and isinstance(event.get("node_id"), str)
                and isinstance(event.get("attempt", 1), int)
            ):
                starts[jid, event["node_id"], event.get("attempt", 1)] = at
    rows = s.execute(
        select(
            WorkItem.job_id,
            WorkItem.node_id,
            WorkItem.stage,
            WorkItem.status,
            WorkItem.attempt,
            WorkItem.updated_at,
            case((WorkItem.stage == "reconcile", WorkItem.result["comparison"].as_string()))
            if compare
            else literal(None),
            case((WorkItem.stage == "reconcile", WorkItem.result["joins"])) if compare else literal(None),
            case((WorkItem.stage == "reconcile", WorkItem.result["read_gaps"])) if compare else literal(None),
            case((WorkItem.node_id == "recognize", WorkItem.result["engines"])) if compare else literal(None),
            case((WorkItem.node_id == "inspect", WorkItem.result["page_count"]))
            if compare
            else literal(None),
        )
        .where(WorkItem.tenant_id == tenant_id, WorkItem.job_id.in_(job_ids))
        .order_by(WorkItem.job_id, WorkItem.node_id, WorkItem.attempt.desc())
    )
    result: dict[str, dict[str, Any]] = {}
    last = None
    # The query orders inspect before recognize, latest attempt first.
    physical: dict[str, int] = {}
    for jid, node, stage, status, attempt, updated, policy, joins, gaps, engines, pages in rows:
        if last == (jid, node):
            continue
        last = (jid, node)
        counts = result.setdefault(jid, {"finished": 0, "total": 0, "stages": {}})
        counts["total"] += 1
        closed = NodeStatus(status).terminal
        counts["finished"] += int(closed)
        if include_steps:
            if (
                node == stage == "reconcile"
                and status in ("partial", "succeeded")
                and (summary := comparison_summary(policy, joins))
            ):
                if (checked := _checked_gaps(gaps, summary["pages"])) is not None:
                    summary["read_gaps"] = len(checked)
                counts["comparison"] = summary
            if node == stage == "inspect" and status in ("partial", "succeeded") and type(pages) is int:
                physical[jid] = pages
            if (
                node == stage == "recognize"
                and status in ("partial", "succeeded", "failed")
                and (coverage := first_read_coverage(engines, physical.get(jid)))
            ):
                counts["first_read"] = coverage
            duration = _ms(starts.get((jid, node, attempt)), updated) if closed else None
            counts.setdefault("steps", []).append(
                {
                    "node_id": node,
                    "stage": stage,
                    "attempt": attempt,
                    "status": status,
                    "run_ms": duration,
                }
            )
        if status in ("ready", "running", "blocked", "failed", "partial"):
            stages = counts["stages"].setdefault(status, [])
            if stage not in stages:
                stages.append(stage)
    if include_steps:
        order = {stage: i for i, stage in enumerate(STAGE_SEQUENCE)}
        for progress in result.values():
            progress["steps"].sort(key=lambda step: order.get(step["stage"], len(order)))
    return result


def _quality_summary(item: WorkItem) -> dict[str, Any] | None:
    if item.status not in {"partial", "succeeded"}:
        return None
    result = item.result or {}
    if item.stage == "extract":
        extraction = result.get("extraction")
        if isinstance(extraction, dict) and extraction.get("contract_coverage") is not None:
            with contextlib.suppress(ValueError):
                report = ContractCoverage.model_validate(extraction["contract_coverage"])
                data = report.model_dump(exclude_none=True)
                if data:
                    return {"contract_coverage": data}
        return None
    if item.stage == "verify":
        return {"review_candidates": len(result.get("reviews", []))}
    if item.stage == "repair":
        summary: dict[str, Any] = {
            k: result[k] for k in ("diagnoses", "attempts", "accepted") if type(result.get(k)) is int
        }
        if result.get("gap_coverage") is not None:
            with contextlib.suppress(ValueError, KeyError):
                gaps = GapCoverage.model_validate(result["gap_coverage"])
                gaps.check_totals(summary["diagnoses"], summary["attempts"], summary["accepted"])
                summary["gap_coverage"] = gaps.model_dump()
        if result.get("limited") is not None:
            with contextlib.suppress(ValueError):
                limited = RepairLimits.model_validate(result["limited"]).model_dump()
                if 0 < sum(limited.values()) <= summary.get("diagnoses", 0) - summary.get("accepted", 0):
                    summary["limited"] = limited
        reason = result.get("exit_reason")
        if reason in get_args(RepairOut.model_fields["exit_reason"].annotation):
            summary["exit_reason"] = reason
        # Trace users can see where a crop was requested. Only the scoped review
        # API may resolve the candidates or disclose what the crop contained.
        stops = result.get("regional_stops")
        if isinstance(stops, list) and 0 < len(stops) <= 16:
            with contextlib.suppress(ValueError):
                summary["regional_stops"] = [
                    RegionalStop.model_validate(stop).model_dump(exclude_none=True) for stop in stops
                ]
        for purpose in ("price", "date"):
            regions = result.get(f"{purpose}_bands")
            if isinstance(regions, list) and 0 < len(regions) <= 8:
                try:
                    port = SigningBand if purpose == "date" else RegionalBand
                    records = [port.model_validate(region) for region in regions]
                    pages = {band.page_index for band in records}
                    if all(band.engine == "E10" for band in records):
                        summary[f"{purpose}_engine"] = "E10"
                except ValueError:
                    continue
                summary[f"{purpose}_pages"] = sorted(pages)
        return summary
    return None


def _skipped_engines(route: dict[str, Any]) -> list[dict[str, str]]:
    """Translate planner decisions without exposing arbitrary provider errors or endpoint metadata."""
    skipped = []
    for row in route.get("rejected", []):
        if not isinstance(row, dict):
            continue
        engine, reason = row.get("engine"), row.get("reason")
        if (
            not isinstance(engine, str)
            or not re.fullmatch(r"E0[1-9]|E10|FIXTURE", engine)
            or not isinstance(reason, str)
        ):
            continue
        if reason == "outside_input_scope" and engine == "E02":
            notes = route.get("notes", [])
            if "E02:scope_inactive" in notes:
                code = "scope_inactive"
            elif "E02:regional_only" in notes:
                code = "regional"
            else:
                code = reason
        elif reason in ("outside_input_scope", "native_text_layer", "budget"):
            code = reason
        elif reason.partition(":")[0] in ("mode", "health", "missing_capability"):
            code = reason.partition(":")[0]
        else:
            continue
        skipped.append({"engine": engine, "reason": code})
    return skipped


def _local_route(route: dict[str, Any], entries: dict[str, Any] | None = None) -> dict[str, Any]:
    """Expose a checked local scheduling decision, never free-form provider notes."""
    from omniocr.routing.local import recovery_reason
    from omniocr.routing.modes import BUDGETS

    selected = route.get("selected")
    mode = route.get("mode")
    before, after = route.get("calls_before"), route.get("calls_after")
    if not isinstance(mode, str) or mode not in BUDGETS or not isinstance(selected, list):
        return {}
    limits = BUDGETS[mode]
    if (
        type(before) is not int
        or before != 0
        or type(after) is not int
        or after != len(selected)
        or after > limits.calls_per_page
    ):
        return {}
    allowed = {
        "cpu:table": [["E10"]],
        "cpu:chinese": [["E10"]],
        "cpu:detail": [["E09"]],
        "cpu:english": [["E09"]],
        "cpu:parallel": [["E09", "E10"], ["E10", "E09"]],
        "cpu:limited": [["E09"], ["E10"]],
    }
    notes = route.get("notes")
    if not isinstance(notes, list):
        return {}
    matching = [key for key in allowed if key in notes]
    if len(matching) != 1:
        return {}
    first = selected
    extra: dict[str, Any] = {}
    analysis = route.get("analysis") or {}
    if "cpu_reserve" in notes:
        if (
            mode != "balanced"
            or notes.count("cpu_reserve") != 1
            or selected not in (["E09", "E10"], ["E10", "E09"])
            or route.get("waves") != [[selected[0]], [selected[1]]]
            or route.get("rejected") != []
            or not isinstance(entries, dict)
            or set(entries) != set(selected)
            or not isinstance(analysis, dict)
            or any(
                not isinstance(e, dict)
                or not isinstance(e.get("invocation_id"), str)
                or not e["invocation_id"]
                or e.get("engine") != k
                for k, e in entries.items()
            )
        ):
            return {}
        primary, reserve = selected
        cause = recovery_reason(entries[primary], analysis.get("content"))
        backup = entries[reserve]
        count = backup.get("observations")
        if (
            not cause
            or entries[primary]["invocation_id"] == backup["invocation_id"]
            or (cause == "empty" and entries[primary].get("receipt_version") != 2)
            or backup.get("status") not in ("failed", "ok")
            or (
                backup["status"] == "ok"
                and (type(count) is not int or count < 0 or backup.get("receipt_version") != 2)
            )
        ):
            return {}
        first = [primary]
        extra["recovery"] = {
            "cause": cause,
            "engine": reserve,
            "outcome": "failed" if backup["status"] == "failed" else "read" if count else "empty",
        }
    if first not in allowed[matching[0]] or len(first) > limits.engines_per_page:
        return {}
    if matching[0] == "cpu:table" and (
        not isinstance(analysis, dict)
        or analysis.get("strategy") != "table"
        or analysis.get("language") not in ("chi_sim", "chi_sim+eng", "eng+chi_sim")
    ):
        return {}
    return {
        "local_route": {
            "reason": matching[0][4:],
            "scheduled": len(first),
            "limit": limits.calls_per_page,
            **extra,
        }
    }


def _peer_page(item: WorkItem, key: str, route: dict[str, Any]) -> dict[str, int]:
    """Both routes must record the same pair. Never forward raw route notes."""
    if item.payload.get("options", {}).get("page_parallelism") != 2:
        return {}
    peers = [
        n.removeprefix("page_peer:")
        for n in route.get("notes", [])
        if isinstance(n, str) and re.fullmatch(r"page_peer:[0-9]{1,8}", n)
    ]
    if len(peers) != 1 or peers[0] == key:
        return {}
    other = (item.result or {}).get("routes", {}).get(peers[0], {})
    if f"page_peer:{key}" not in other.get("notes", []) or other.get("selected") != route.get("selected"):
        return {}
    return {"peer_page": int(peers[0])}


def _visible_ocr(engine: Any, include_custom: bool) -> bool:
    """Custom IDs contain a user alias. Use the same visibility as first-read receipts."""
    return isinstance(engine, str) and (
        bool(re.fullmatch(r"E0[1-9]|E10|FIXTURE", engine)) or (include_custom and is_custom_ocr(engine))
    )


def _page_routes(item: WorkItem, *, include_custom: bool) -> list[dict[str, Any]]:
    if item.stage != "recognize" or item.status not in {"partial", "succeeded"}:
        return []
    out = []
    for key, route in (item.result or {}).get("routes", {}).items():
        if not re.fullmatch(r"[0-9]{1,8}", key) or not route.get("analysis"):
            continue
        try:
            signals = PageAnalysis.model_validate(route["analysis"], strict=True)
        except ValueError:
            continue
        out.append(
            {
                "page_index": int(key),
                **signals.model_dump(),
                **_local_route(route, (item.result or {}).get("engines", {}).get(key)),
                **_peer_page(item, key, route),
                "skipped": _skipped_engines(route),
                "capability_fallback": any(
                    isinstance(note, str) and note.startswith("family_capability_unavailable:")
                    for note in route.get("notes", [])
                ),
                "selected": [e for e in route.get("selected", []) if _visible_ocr(e, include_custom)],
            }
        )
    return out


def _recognition_sources(item: WorkItem, *, include_custom: bool) -> list[dict[str, Any]]:
    """Only committed, bounded engine summaries. Never project arbitrary provider metadata."""
    if item.stage != "recognize" or item.status not in {"partial", "succeeded"}:
        return []
    rows = []
    for page, entries in (item.result or {}).get("engines", {}).items():
        if not re.fullmatch(r"0|[1-9][0-9]{0,7}", page) or not isinstance(entries, dict):
            continue
        for eid, entry in entries.items():
            if not isinstance(entry, dict) or (eid != "PDF_TEXT" and not _visible_ocr(eid, include_custom)):
                continue
            status = entry.get("status")
            if status not in ("ok", "failed"):
                continue
            count = entry.get("observations")
            scope = entry.get("scope")
            cache = entry.get("cache")
            rows.append(
                {
                    "page_index": int(page),
                    "engine": eid,
                    "status": status,
                    "has_receipt": bool(
                        status == "ok"
                        and isinstance(entry.get("evidence_sha256"), str)
                        and re.fullmatch("[0-9a-f]{64}", entry["evidence_sha256"])
                    ),
                    "observations": count if type(count) is int and count >= 0 else None,
                    "scope": scope if scope in ("offline_real", "mock", "authorized_live") else None,
                    "cache": cache if cache in ("hit", "miss") else None,
                }
            )
    return sorted(rows, key=lambda row: (row["page_index"], row["engine"]))


_GAPS = TypeAdapter(ReadGaps)


def _checked_gaps(raw: Any, pages: int) -> ReadGaps | None:
    """No zero count for a legacy, malformed or out-of-range receipt."""
    if not isinstance(raw, dict) or len(raw) > pages:
        return None
    try:
        parsed = _GAPS.validate_python(raw, strict=True)
    except ValueError:
        return None
    return parsed if all(int(key) < pages for key in parsed) else None


def _page_outcomes(item: WorkItem, *, include_read_gaps: bool = False) -> list[dict[str, Any]]:
    """Expose only page numbers and enumerated outcomes from committed joins."""
    if item.stage != "reconcile" or item.status not in {"partial", "succeeded"}:
        return []
    result = item.result or {}
    rows = _join_pages(result)
    if not include_read_gaps:
        return rows
    if result.get("comparison") == "ordered_lines_v1" and (
        gaps := _checked_gaps(result.get("read_gaps"), len(rows))
    ):
        for row in rows:
            if reason := gaps.get(str(row["page_index"])):
                row["read_gap"] = reason
    return rows


def comparison_summary(policy: str | None, joins: list[dict[str, Any]] | None) -> dict[str, int] | None:
    """Share the timeline decoder. Unknown or incomplete reports cannot imply agreement."""
    if policy != "ordered_lines_v1" or not joins:
        return None
    outcomes = _join_pages({"comparison": policy, "joins": joins})
    categories = ("agree", "conflict", "single_lineage", "optional_missing", "no_comparable_text")
    if not outcomes or any(
        row.get("comparison") not in categories or not row.get("required") for row in outcomes
    ):
        return None
    counts = dict.fromkeys(categories, 0)
    for row in outcomes:
        counts[row["comparison"]] += 1
    return {
        **counts,
        "pages": len(outcomes),
        "multiple_lineages": sum(row["sources"] >= 2 for row in outcomes),
    }


def _join_pages(result: dict[str, Any]) -> list[dict[str, Any]]:
    rows: dict[int, dict[str, Any]] = {}
    for report in result.get("joins", []):
        physical = report.get("join_kind") == "all_required"
        if not physical and report.get("join_kind") != "independent_evidence":
            continue
        prefix = "physical_page:" if physical else "page_text:"
        accepted = set(report.get("accepted", []))
        missing = set(report.get("missing", []))
        uncertain = {v["target"]: v["reason"] for v in report.get("uncertain", [])}
        for key in ("required_targets", "optional_targets"):
            for target in report.get(key, []):
                if not re.fullmatch(prefix + r"[0-9]{1,8}", target):
                    continue
                index = int(target[len(prefix) :])
                row = rows.setdefault(index, {"page_index": index})
                if physical:
                    row["required"] = key == "required_targets"
                    row["received"] = True if target in accepted else False if target in missing else None
                elif result.get("comparison") == "ordered_lines_v1":
                    row["sources"] = len(report.get("used_lineages", {}).get(target, []))
                    reason = uncertain.get(target)
                    if target in accepted:
                        row["comparison"] = "agree"
                    elif reason in {"single_lineage", "conflict", "optional_missing", "no_comparable_text"}:
                        row["comparison"] = reason
    return [rows[k] for k in sorted(rows)]


def _assignment(item: WorkItem, plans: dict[str, PlanRevisionRow]) -> dict[str, Any] | None:
    payload = item.payload or {}
    plan = plans.get(payload.get("plan_digest", ""))
    if not plan:
        return None
    node = next((n for n in plan.plan.get("nodes", []) if n["node_id"] == item.node_id), None)
    if not node or node["agent"] != payload.get("agent") or node["stage"] != item.stage:
        return None
    spec = AGENTS.get(node["agent"])
    if not spec or spec.fingerprint() != payload.get("agent_spec_version"):
        return None
    return {
        "agent": spec.ref,
        "plan_revision": plan.revision,
        "required": node["required"],
        "budget_units": node["budget_units"],
        "output_port": spec.output_port,
        "successor_of": code_only(payload.get("successor_of")),
        "commit_owner": "revision.commit" in node["tools"],
    }


def _takeovers(
    s: Session, items: list[WorkItem], events: Sequence[JobEvent], *, include_custom: bool
) -> dict[str, dict[str, Any]]:
    """A lease takeover is distinct from replanning or manually starting a new job.

    Count receipt states once per invocation. Page links only come from committed
    results bound to this attempt, never from request strings or error messages.
    """
    expired = {
        (i.node_id, i.attempt) for i in items if i.status == "failed" and i.error_code == "LEASE_EXPIRED"
    }
    resumed = [i for i in items if (i.node_id, i.attempt - 1) in expired]
    if not resumed:
        return {}
    late = Counter(
        (e.payload["node_id"], e.payload["attempt"])
        for e in events
        if e.kind == "node.late_result_ignored"
        and isinstance(e.payload, dict)
        and isinstance(e.payload.get("node_id"), str)
        and type(e.payload.get("attempt")) is int
    )
    result: dict[str, dict[str, Any]] = {}
    links: dict[tuple[str, str], tuple[int, str]] = {}
    for item in resumed:
        result[item.id] = {
            "from_attempt": item.attempt - 1,
            "late_ignored": late[item.node_id, item.attempt - 1] + late[item.node_id, item.attempt],
            "reused": 0,
            "sent": 0,
            "blocked": 0,
            "pages": [],
        }
        if item.stage != "recognize" or item.status not in {"succeeded", "partial"}:
            continue
        engines = (item.result or {}).get("engines", {})
        for row in _recognition_sources(item, include_custom=include_custom):
            index, engine = row["page_index"], row["engine"]
            ref = engines[str(index)][engine].get("invocation_id")
            if isinstance(ref, str):
                links[item.id, ref] = (index, engine)

    for item_id, ref, tool, provider, state, sent, reason in s.execute(
        select(
            Invocation.work_item_id,
            Invocation.id,
            Invocation.tool,
            Invocation.provider,
            Invocation.state,
            Invocation.wire_digest.is_not(None),
            Invocation.reason,
        ).where(Invocation.job_id == resumed[0].job_id, Invocation.work_item_id.in_(list(result)))
    ):
        report = result[item_id]
        report["sent"] += int(sent)
        report["reused"] += int(state == "reused")
        report["blocked"] += int(state == "blocked")
        page = links.get((item_id, ref))
        if page is None or tool != "ocr.recognize" or page[1] != provider:
            continue
        if state == "reused":
            action = "reused"
        elif state == "blocked":
            action = "uncertain" if (reason or "").startswith("UNKNOWN_DELIVERY:") else "unavailable"
        elif sent:
            action = "sent"
        else:
            continue
        report["pages"].append({"page_index": page[0], "engine": provider, "action": action})
    for report in result.values():
        report["pages"].sort(key=lambda row: (row["page_index"], row["engine"]))
    return result


def _retry_summaries(
    s: Session,
    items: list[WorkItem],
    pinned: dict[str, PlanRevisionRow],
    ledger: Sequence[BudgetEntry],
    *,
    include_custom: bool,
) -> dict[str, dict[str, Any]]:
    """Only expose pinned target codes, integer counts and outcomes. No request identifiers or text."""
    retries = [i for i in items if i.stage == "recognize" and i.node_id != i.stage]
    if not retries:
        return {}
    jid = retries[0].job_id
    sent: dict[str, int] = {}
    for item_id in s.scalars(
        select(Invocation.work_item_id).where(
            Invocation.job_id == jid, Invocation.tool == "ocr.recognize", Invocation.wire_digest.is_not(None)
        )
    ):
        sent[item_id] = sent.get(item_id, 0) + 1
    reserved = {b.ref: b.units for b in ledger if b.entry_kind == "reserve"}
    charges: dict[tuple[str, int], set[str]] = {}
    for node, attempt, key in s.execute(
        select(ToolCall.node_id, ToolCall.attempt, ToolCall.call_key).where(
            ToolCall.job_id == jid,
            ToolCall.tool == "ocr.recognize",
            ToolCall.decision == "allow",
            ToolCall.reason == "granted",
        )
    ):
        if key:
            charges.setdefault((node, attempt), set()).add("tool:" + key)
    result = {}
    for item in retries:
        row = pinned.get(item.payload.get("plan_digest", ""))
        if not row:
            continue
        plan = PlanRevision.from_json(row.plan)
        delta = plan.delta_for(item.node_id)
        if not delta or not delta.retry_targets or plan.digest != row.digest:
            continue
        targets = []
        for target in delta.retry_targets:
            if not _visible_ocr(target.engine, include_custom) or target.reason not in {
                c.value for c in TRANSIENT
            }:
                continue
            entry = (
                (item.result or {}).get("engines", {}).get(str(target.page_index), {}).get(target.engine, {})
            )
            if not NodeStatus(item.status).terminal:
                outcome = "pending"
            elif item.status in ("partial", "succeeded") and entry.get("status") == "ok":
                outcome = "recovered"
            else:
                outcome = "unresolved"
            targets.append(
                dict(
                    page_index=target.page_index, engine=target.engine, reason=target.reason, outcome=outcome
                )
            )
        result[item.id] = {
            "targets": targets,
            "dispatches": sent.get(item.id, 0),
            "reserved_units": sum(
                reserved.get(k, 0) for k in charges.get((item.node_id, item.attempt), set())
            ),
        }
    return result


def build_trace(
    s: Session, job: Job, detail: Detail, *, include_read_gaps: bool = False, include_first_read: bool = False
) -> dict[str, Any]:
    items = ordered_job_items(s, job.id)
    plans = (
        s.execute(
            select(PlanRevisionRow).where(PlanRevisionRow.job_id == job.id).order_by(PlanRevisionRow.revision)
        )
        .scalars()
        .all()
    )
    pinned = {p.digest: p for p in plans}
    ledger = s.execute(select(BudgetEntry).where(BudgetEntry.job_id == job.id)).scalars().all()
    events = (
        s.execute(select(JobEvent).where(JobEvent.job_id == job.id).order_by(JobEvent.seq)).scalars().all()
    )
    started = {
        (e.payload.get("node_id"), e.payload.get("attempt", 1)): e.created_at
        for e in events
        if e.kind == "node.started" and e.payload
    }
    budget: dict[str, int] = {}
    for b in ledger:
        budget[b.entry_kind] = budget.get(b.entry_kind, 0) + b.units
    takeovers = _takeovers(s, items, events, include_custom=include_first_read)
    retries = _retry_summaries(s, items, pinned, ledger, include_custom=include_first_read)
    first_read: dict[str, Any] = {}
    if include_first_read:
        latest = {i.node_id: i for i in sorted(items, key=lambda item: item.attempt)}
        inspect, initial = latest.get("inspect"), latest.get("recognize")
        if (
            inspect
            and initial
            and inspect.status in ("partial", "succeeded")
            and initial.status in ("partial", "succeeded", "failed")
            and initial.stage == "recognize"
        ):
            report = inspect.result or {}
            pages = report.get("pages")
            if (
                isinstance(pages, list)
                and type(report.get("page_count")) is int
                and report["page_count"] == len(pages)
                and (rows := reported_pages((initial.result or {}).get("engines"), len(pages)))
            ):
                first_read[initial.id] = rows
    trace: dict[str, Any] = {
        "job": {
            "job_id": job.id,
            "status": job.status,
            "error_code": code_only(job.error_code),
            "stop_reason": stop_reason(job.error_code),
            **verified_stops(s, [job]).get(job.id, {}),
            "profile": job.profile,
            "authorization_epoch": job.authorization_epoch,
            "result_revision": job.result_revision,
        },
        "plans": [
            {
                "revision": p.revision,
                "digest": p.digest,
                "pattern": p.plan.get("pattern", "deterministic_sequence"),
                "parent_revision": p.plan.get("parent_revision"),
                "reason_code": code_only(p.plan.get("reason_code")),
                "nodes": len(p.plan.get("nodes", [])),
            }
            for p in plans
        ],
        "nodes": [
            {
                "node_id": i.node_id,
                "stage": i.stage,
                "depends_on": i.depends_on,
                "attempt": i.attempt,
                "status": i.status,
                "error_code": code_only(i.error_code),
                "assignment": _assignment(i, pinned),
                **(
                    {"lease_expires_at": i.lease_expires_at.isoformat()}
                    if i.status == NodeStatus.RUNNING.value and i.lease_expires_at is not None
                    else {}
                ),
                **({"takeover": takeovers[i.id]} if i.id in takeovers else {}),
                **({"retry": retries[i.id]} if i.id in retries else {}),
                "page_outcomes": _page_outcomes(i, include_read_gaps=include_read_gaps),
                "recognition_sources": _recognition_sources(i, include_custom=include_first_read),
                **({"first_read_pages": first_read[i.id]} if i.id in first_read else {}),
                "page_routes": _page_routes(i, include_custom=include_first_read),
                "quality_summary": _quality_summary(i),
                "agent_spec_version": (i.payload or {}).get("agent_spec_version"),
                "tool_registry_digest": (i.payload or {}).get("tool_registry_digest"),
                "plan_digest": (i.payload or {}).get("plan_digest"),
                "config_digest": ((i.payload or {}).get("config_snapshot") or {}).get("digest"),
                "context_manifest_ids": (i.payload or {}).get("context_manifest_ids", []),
                "input_bundle_id": (i.payload or {}).get("input_bundle_id"),
                "queued_ms": _ms(i.available_at, started.get((i.node_id, i.attempt))),
                # A claim precedes node.started. Only a finished attempt can have an end time.
                # A lease expiry fences the attempt without observing when its worker stopped.
                "run_ms": _ms(started.get((i.node_id, i.attempt)), i.updated_at)
                if NodeStatus(i.status).terminal and i.error_code != "LEASE_EXPIRED"
                else None,
            }
            for i in items
        ],
        "budget": {"limit_units": job.budget_units, **budget},
        "events": [_event(e) for e in events],
    }
    if detail == "operator":
        calls = s.execute(
            select(ToolCall).where(ToolCall.job_id == job.id).order_by(ToolCall.created_at)
        ).scalars()
        invs = s.execute(
            select(Invocation).where(Invocation.job_id == job.id).order_by(Invocation.created_at)
        )
        mans = s.execute(
            select(ContextManifestRow)
            .where(ContextManifestRow.job_id == job.id)
            .order_by(ContextManifestRow.created_at, ContextManifestRow.id)
        )
        trace["tool_calls"] = [
            {
                "node_id": c.node_id,
                "attempt": c.attempt,
                "tool": c.tool,
                "decision": c.decision,
                "reason": code_only(c.reason),
                "requested_by": c.requested_by,
                "args_digest": c.args_digest,
                "outcome": c.outcome,
                "billable_units": c.billable_units,
                "result": None
                if c.result is None
                else {**c.result, "reason_code": code_only(c.result.get("reason_code"))},
            }
            for c in calls
        ]
        trace["invocations"] = [
            {
                "invocation_id": v.id,
                "node_id": v.node_id,
                "attempt": v.attempt,
                "tool": v.tool,
                "provider": v.provider,
                "delivery": v.delivery,
                "state": v.state,
                "reason": code_only(v.reason),
                "work_key": v.work_key,
                "request_fp": v.request_fp,
                "wire_digest": v.wire_digest,
                "materialized_refs": list(v.materialized or []),
                "result_artifact_id": v.result_artifact_id,
                "billable_units": v.billable_units,
            }
            for v in invs.scalars()
        ]
        trace["context_manifests"] = [
            {
                "manifest_id": m.id,
                "node_id": m.node_id,
                "digest": m.digest,
                "input_digest": m.manifest.get("input_digest"),
                "attempt": m.manifest.get("attempt_id"),
                **{
                    key: len(m.manifest[key]) if isinstance(m.manifest.get(key), list) else None
                    for key in ("authorized", "selected", "materialized", "omitted")
                },
                "context_builder_version": m.manifest.get("context_builder_version"),
                "context": _context_summary(m.manifest),
            }
            for m in mans.scalars()
        ]
    return trace
