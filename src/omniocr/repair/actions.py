"""Allowlisted repair actions, the local cascade and deterministic ranking (FR-15.2, FR-15.5).

Cascade per diagnosis: trusted native text -> same engine on the ROI -> targeted CV variant of the ROI
-> independent engine on the ROI -> (structured extraction is recomputed afterwards) -> human review.
Unavailable steps are skipped with a recorded reason. Ranking is rule-based: critical-field risk,
then bounded party lines and vertical cells, then severity and area."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from omniocr.repair.diagnose import Diagnosis

POLICY_VERSION = "repair-rules-v16"
ActionKind = Literal[
    "native_text_roi", "roi_recognize", "roi_variant_recognize", "independent_engine_roi", "human_review"
]
ALLOWED: frozenset[str] = frozenset(ActionKind.__args__)  # type: ignore[attr-defined]
VARIANT_OPS = ("CV22",)  # bounded small-text upscale; other operators need ablation evidence first
TABLE_VARIANT = "CV24"  # rules erased, geometry unchanged; accepted only if more cells get localized text
VERTICAL_VARIANT = "VSTACK"  # upright glyph column restacked into one line; boxes map back per glyph
COST = {
    "native_text_roi": 0,
    "roi_recognize": 3,
    "roi_variant_recognize": 3,
    "independent_engine_roi": 3,
    "human_review": 0,
}

CASCADE: dict[str, tuple[str, ...]] = {
    "missing_region": (
        "native_text_roi",
        "roi_recognize",
        "roi_variant_recognize",
        "independent_engine_roi",
        "human_review",
    ),
    "format_line": ("roi_recognize", "human_review"),
    "invoice_label": ("roi_recognize", "human_review"),
    "name_line": ("roi_variant_recognize", "human_review"),
    "party_line": ("roi_variant_recognize", "human_review"),
    "cny_words": ("roi_recognize", "human_review"),
    "amount_digit": ("roi_recognize", "human_review"),
    "critical_conflict": ("native_text_roi", "independent_engine_roi", "human_review"),
    "page_engine_failed": ("independent_engine_roi", "human_review"),
    "unreadable": ("human_review",),
    "table_unread": ("roi_variant_recognize", "independent_engine_roi", "human_review"),
    # a column the worker refuses as a stack is not a vertical label: nothing to hand to review
    "vertical_stack": ("roi_variant_recognize", "independent_engine_roi"),
}


@dataclass(frozen=True)
class RepairAction:
    kind: str
    target: str  # diagnosis id
    params: dict[str, Any]
    expected_cost: int
    reason: str
    policy_version: str = POLICY_VERSION

    def __post_init__(self) -> None:
        if self.kind not in ALLOWED:
            raise ValueError(f"action {self.kind!r} is not allowlisted")


@dataclass
class Capabilities:
    engines: dict[str, str | None]  # engine id -> lineage (only engines that may be called)
    roi_engines: frozenset[str]  # declared recognize_regions or page recognition on crops
    trusted_native_text_pages: frozenset[int] = frozenset()
    skipped: list[tuple[str, str]] = field(default_factory=list)


def _layout(d: Diagnosis) -> dict[str, Any]:
    if d.kind == "cny_words":
        return {"layout": "cny_words"}
    if d.kind == "name_line":
        return {"layout": "line", "variant": "NAME_LINE"}
    if d.kind == "party_line":
        return {"layout": "line", "variant": "CONTRACT_LINE"}
    if d.kind in ("invoice_label", "format_line"):
        return {"layout": "line"}
    if d.kind == "amount_digit":
        return {"layout": "amount"}
    if d.kind == "vertical_stack":
        return {"layout": "line", "variant": VERTICAL_VARIANT}
    return {"layout": "line"} if "ROW_TRUNCATED" in d.reason_codes else {}


def cascade(d: Diagnosis, caps: Capabilities, used_lineages: set[str | None]) -> list[RepairAction]:
    """Concrete actions for one diagnosis in cascade order; skipped steps are recorded on ``caps``."""
    out: list[RepairAction] = []
    if d.kind in ("price_band", "date_band"):
        from omniocr.repair.date_band import VERSION as SIGNING_VERSION
        from omniocr.repair.price_band import VERSION

        if d.evidence.get("mobile_pdf400"):
            from omniocr.repair import mobile_band

            if "E10" in caps.engines and d.region:
                out.append(
                    RepairAction(
                        "roi_recognize",
                        d.diagnosis_id,
                        {"engine": "E10"},
                        COST["roi_recognize"],
                        "check original PDF at 400 DPI",
                        mobile_band.DATE if d.kind == "date_band" else mobile_band.PRICE,
                    )
                )
        elif "E02" in caps.engines and d.region:
            out.append(
                RepairAction(
                    "independent_engine_roi",
                    d.diagnosis_id,
                    {"engine": "E02"},
                    COST["independent_engine_roi"],
                    "review signing date" if d.kind == "date_band" else "review price band",
                    SIGNING_VERSION if d.kind == "date_band" else VERSION,
                )
            )
        out.append(RepairAction("human_review", d.diagnosis_id, {}, 0, "cascade end"))
        return out
    for kind in CASCADE[d.kind]:
        if kind == "native_text_roi":
            if d.page_index not in caps.trusted_native_text_pages:
                caps.skipped.append((d.diagnosis_id, "native_text_roi:no_trusted_text_layer"))
                continue
            out.append(RepairAction(kind, d.diagnosis_id, {}, COST[kind], "trusted native text first"))
        elif kind in ("roi_recognize", "roi_variant_recognize"):
            same = [e for e in caps.engines if e in caps.roi_engines and caps.engines[e] in used_lineages]
            if d.kind in (
                "amount_digit",
                "invoice_label",
                "cny_words",
                "party_line",
                "name_line",
                "format_line",
            ):
                same = [e for e in same if e == "E09"]
            if not same or d.region is None:
                caps.skipped.append((d.diagnosis_id, f"{kind}:no_roi_capable_engine"))
                continue
            params: dict[str, Any] = {"engine": same[0], **_layout(d)}
            if kind == "roi_recognize" and d.kind == "vertical_stack":
                continue
            if kind == "roi_variant_recognize" and "variant" not in params:
                params["variant"] = TABLE_VARIANT if d.kind == "table_unread" else VARIANT_OPS[0]
            version = POLICY_VERSION
            if d.kind == "format_line":
                version = (
                    "contract-amount-v1" if d.evidence.get("field") == "amount" else "contract-format-v1"
                )
            out.append(
                RepairAction(kind, d.diagnosis_id, params, COST[kind], f"{d.kind}: same-lineage ROI", version)
            )
        elif kind == "independent_engine_roi":
            indep = [
                e
                for e in caps.engines
                if caps.engines[e] is not None
                and caps.engines[e] not in used_lineages
                and e in caps.roi_engines
            ]
            if not indep:
                caps.skipped.append((d.diagnosis_id, "independent_engine_roi:no_independent_lineage"))
                continue
            out.append(
                RepairAction(
                    kind,
                    d.diagnosis_id,
                    {"engine": indep[0], **_layout(d)},
                    COST[kind],
                    "independent lineage",
                )
            )
        else:
            out.append(RepairAction("human_review", d.diagnosis_id, {}, 0, "cascade end"))
    return out


def rank(diagnoses: Sequence[Diagnosis], page_area: dict[int, float]) -> list[Diagnosis]:
    def key(d: Diagnosis) -> tuple[int, int, int, float, str]:
        area = 0.0
        if d.region is not None and page_area.get(d.page_index):
            x0, y0, x1, y1 = d.region
            area = max(0.0, x1 - x0) * max(0.0, y1 - y0) / page_area[d.page_index]
        sev = {"high": 0, "medium": 1, "low": 2}[d.severity]
        # A ruled vertical label can determine ownership of an entire section.
        # Unbounded vertical text retains its usual severity and area ordering.
        bounded = d.kind == "party_line" or (d.kind == "vertical_stack" and bool(d.evidence.get("cell")))
        priority = 0 if d.critical_field else 1 if bounded else 2
        # Do not undo price_regions' explicit-clause ranking by sorting on
        # crop size before the per-job re-read budget is consumed.
        price = int(d.evidence.get("cue_priority", 0)) if d.kind in ("price_band", "date_band") else 0
        return (priority, sev, -price, -area, d.diagnosis_id)

    return sorted(diagnoses, key=key)


def table_review_only(mode: str, engine: str, page_engines: dict[str, Any]) -> bool:
    """A CV24 table pass from Paddle can overwrite good rows in paired audits."""
    return (
        mode == "audit"
        and engine == "E04"
        and all(page_engines.get(e, {}).get("status") == "ok" for e in ("E04", "E09"))
    )
