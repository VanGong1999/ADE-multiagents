"""Typed stage ports (FR-21.1). Every handoff is validated against a closed schema when produced and
again when consumed; anything else is an INVALID_HANDOFF and never reaches the next agent."""

from __future__ import annotations

import functools
import hashlib
import json
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from omniocr.domain.deskew import DeskewProbe, DeskewReport
from omniocr.domain.orientation import OrientationReport
from omniocr.domain.regional import MAX_BAND_HEIGHT, MAX_BAND_PIXELS
from omniocr.domain.script import ScriptReport
from omniocr.engines.base import VisualRegion
from omniocr.operations import body_route as routing
from omniocr.operations.splits import SplitResult
from omniocr.operations.template_route import TemplateRoute

PageClass = Literal["native", "scanned", "hybrid", "unknown"]


class _Port(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


Matrix3 = list[list[float]]


class _PageIdentity(_Port):
    """Physical page_index (0-based) and page_number (1-based) are fixed; printed_label is independent."""

    index: int = Field(ge=0)
    page_number: int = Field(ge=1)

    @model_validator(mode="after")
    def _numbering(self) -> _PageIdentity:
        if self.page_number != self.index + 1:
            raise ValueError("page_number must equal index + 1")
        return self


class InspectPage(_PageIdentity):
    printed_label: str | None = None
    width_pt: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    height_pt: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    width_px: int | None = Field(default=None, gt=0)
    height_px: int | None = Field(default=None, gt=0)
    rotation: int
    mediabox: list[float] | None = Field(default=None, min_length=4, max_length=4)
    cropbox: list[float] | None = Field(default=None, min_length=4, max_length=4)
    page_class: PageClass = "unknown"
    text_layer_trust: Literal["trusted", "untrusted", "absent"] | None = None
    class_reasons: list[str] = Field(default_factory=list)
    features: dict[str, float | int | bool] | None = None
    decode: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _size(self) -> InspectPage:
        if (self.width_pt is None) != (self.height_pt is None) or (self.width_px is None) != (
            self.height_px is None
        ):
            raise ValueError("page dimensions must be complete pairs")
        if (self.width_pt is None) == (self.width_px is None):
            raise ValueError("exactly one of PDF points or raster pixels describes the page size")
        return self


class InspectFailedPage(_PageIdentity):
    failed: Literal[True]
    reason: str


class ActiveContent(_Port):
    """Active PDF content found at inspect; recorded for review and audit, never executed or extracted."""

    javascript_actions: int = Field(ge=0)
    attachments: int = Field(ge=0)
    markers: list[str] = Field(default_factory=list)


class OfficePDF(_Port):
    artifact_id: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    converter: Literal["libreoffice-mac-v1"]


class InspectOut(_Port):
    office_pdf: OfficePDF | None = None
    page_count: int = Field(ge=1)
    pages: list[InspectPage | InspectFailedPage]
    has_text_layer: bool | None
    media_type: str
    signed: bool = False
    active_content: ActiveContent | None = None

    @model_validator(mode="after")
    def _render_geometry(self) -> InspectOut:
        if len(self.pages) != self.page_count:
            raise ValueError("inspection must account for every page")
        pdf = self.media_type == "application/pdf" or self.office_pdf is not None
        for index, page in enumerate(self.pages):
            if page.index != index:
                raise ValueError("inspection pages must be in physical order")
            if isinstance(page, InspectPage) and (page.width_pt is not None) != pdf:
                raise ValueError("page geometry does not match the render source")
        return self


class ImageStats(_Port):
    grid_count: int | None = Field(None, ge=0)
    ink_count: int | None = Field(None, ge=0)
    ink: float | None = Field(None, ge=0, le=1)
    median_ink_height: float | None = Field(None, gt=0)
    contrast: float | None = Field(None, ge=0, le=255)
    edge_variance: float | None = Field(None, ge=0, allow_inf_nan=False)


class PageAnalysis(_Port):
    deskew: DeskewProbe | None = None
    language: Literal["eng", "chi_sim", "chi_sim+eng", "eng+chi_sim"] | None = None
    manual_language: bool = False
    script: ScriptReport | None = None
    page_class: PageClass
    layer: Literal["trusted", "untrusted", "absent"] | None
    layer_enabled: bool
    layer_truncated: bool = False
    hidden_text: bool = False
    width_px: int = Field(gt=0)
    height_px: int = Field(gt=0)
    dpi: int | None = Field(ge=36, le=600)
    requested_dpi: int = Field(ge=72, le=600)
    controls: bool
    content: Literal["blank", "sparse", "content"]
    stats: ImageStats
    strategy: Literal["native", "table", "detail", "hybrid", "standard"]

    @model_validator(mode="after")
    def _language(self) -> PageAnalysis:
        if (
            self.manual_language
            and not self.language
            or self.script
            and (self.manual_language or self.language != self.script.language)
            or self.strategy == "native"
            and self.language
        ):
            raise ValueError("inconsistent page language")
        return self


class RenderedPage(_Port):
    deskew: DeskewReport | None = None
    grid_artifact_id: str | None = None
    script: ScriptReport | None = None
    index: int = Field(ge=0)
    artifact_id: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    width_px: int = Field(gt=0)
    height_px: int = Field(gt=0)
    dpi: int | None = Field(ge=36, le=600)
    requested_dpi: int = Field(ge=72, le=600)
    downsampled: bool
    applied_turn: Literal[0, 90, 180, 270] = 0
    orientation: OrientationReport | None = None
    unturned_artifact_id: str | None = None
    rotation: int
    pdf_points: list[float] | None = Field(min_length=2, max_length=2)
    cropbox: list[float] | None = None
    mediabox: list[float] | None = None
    page_to_px: Matrix3 | None = None
    decode: dict[str, Any] | None = None
    alpha_artifact_id: str | None = None
    ink_regions_artifact_id: str | None = None
    ink_regions_truncated: bool = False
    ruled_tables_artifact_id: str | None = None
    form_controls_artifact_id: str | None = None
    text_layer_artifact_id: str | None = None
    content_class: Literal["blank", "sparse", "content"]
    checkpoint: Literal["fresh", "reused"]
    stats: ImageStats | None = None

    @model_validator(mode="after")
    def _orientation(self) -> RenderedPage:
        if bool(self.grid_artifact_id) != bool(self.deskew and self.deskew.grids):
            raise ValueError("invalid grid artifact")
        dims = (self.width_px, self.height_px)
        digest = self.sha256
        if self.deskew:
            if self.deskew.size() != dims or (
                not self.deskew.angle_ccw and self.deskew.original_sha256 != digest
            ):
                raise ValueError("deskew disagrees with render")
            dims = (self.deskew.width, self.deskew.height)
            digest = self.deskew.original_sha256
        report = self.orientation
        if report:
            if not report.original_sha256 or self.applied_turn != (report.clockwise or 0):
                raise ValueError("orientation disagrees with render")
            if not self.applied_turn and report.original_sha256 != digest:
                raise ValueError("unturned page digest changed")
            size = (report.width, report.height)
            if dims != (size[::-1] if self.applied_turn % 180 else size):
                raise ValueError("invalid orientation bounds")
        if bool(self.unturned_artifact_id) != bool(report and self.applied_turn):
            raise ValueError("missing or unexpected original orientation artifact")
        return self


class FailedPage(_Port):
    index: int = Field(ge=0)
    failed: Literal[True]
    reason: str


class RenderOut(_Port):
    pages: list[RenderedPage | FailedPage]
    source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class EngineAttempt(_Port):
    receipt_version: Literal[2] | None = None
    evidence_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    visual_regions: list[VisualRegion] = Field(default_factory=list, max_length=512)

    engine: str
    table_cells: list[tuple[str, str, int, int, int, int]] = Field(default_factory=list, max_length=20000)
    status: Literal["ok", "failed"]
    error: str | None = None
    cache: Literal["hit", "miss"] | None = None
    invocation_id: str | None = None
    reused_invocation: str | None = None
    raw_artifact_id: str | None = None
    scope: Literal["mock", "offline_real", "authorized_live"] | None = None
    engine_version: str | None = None
    observations: int | None = Field(default=None, ge=0)
    amount_digit_alerts: list[str] = Field(default_factory=list, max_length=32)
    lineage: str | None = None
    warnings: list[Literal["empty_result", "lineage_unknown"]] = Field(default_factory=list)
    health: Literal["configured", "ready", "degraded", "open", "disabled", "unverified"] | None = None

    @model_validator(mode="after")
    def check_regions(self) -> EngineAttempt:
        if self.visual_regions and (self.status != "ok" or self.engine != "E01"):
            raise ValueError("unexpected visual regions")
        for i, v in enumerate(self.visual_regions):
            if v.parent is not None and (v.parent >= i or self.visual_regions[v.parent].kind != "figure"):
                raise ValueError("invalid image reference")
        return self


class RouteRejection(_Port):
    engine: str
    reason: str


class RouteRecord(_Port):
    analysis: PageAnalysis | None = None
    page_index: int = Field(ge=0)
    mode: Literal["fast", "balanced", "accurate", "audit", "compare"]
    family: str
    selected: list[str]
    waves: list[list[str]] = Field(default_factory=list)
    rejected: list[RouteRejection]
    route_reason: str
    calls_before: int = Field(ge=0)
    calls_after: int = Field(ge=0)
    exhausted: bool
    notes: list[str]


class RecognizeOut(_Port):
    engines: dict[str, dict[str, EngineAttempt]]
    routes: dict[str, RouteRecord]


class _Rejected(_Port):
    result_id: str
    reason: str


class _Uncertain(_Port):
    target: str
    reason: str


class JoinReportPort(_Port):
    plan_revision: int = Field(ge=1)
    join_kind: Literal[
        "all_required", "independent_evidence", "structural_continuation", "optional_enrichment"
    ]
    required_targets: list[str]
    optional_targets: list[str]
    input_digests: dict[str, str]
    deadline_at: float | None
    accepted: list[str]
    rejected: list[_Rejected]
    missing: list[str]
    uncertain: list[_Uncertain]
    duplicate: list[str]
    late: list[str]
    used_lineages: dict[str, list[str]]
    outcome: Literal["complete", "partial", "failed", "review", "unresolved", "degraded"]


class TablePort(_Port):
    page_index: int = Field(ge=0)
    table_id: str
    rows: int = Field(ge=1)
    cols: int = Field(ge=1)
    cells: int = Field(ge=1)
    lines_in_cells: int = Field(ge=0)
    straddling_lines: int = Field(ge=0)
    irregular: bool
    split_lines: int = Field(default=0, ge=0)


ReadGap = Literal["page_missing", "reader_failed", "scope_inactive", "reader_unavailable", "empty_peer"]
ReadGaps = dict[Annotated[str, Field(pattern=r"^(0|[1-9][0-9]{0,7})$")], ReadGap]


class ReconcileOut(_Port):
    body_votes: list[routing.Vote] | None = None
    draft_ir_artifact_id: str
    draft_ir_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    fusion_report_artifact_id: str
    layout_artifact_id: str
    decisions: dict[Literal["accepted", "provisional", "needs_review", "unreadable", "missing"], int]
    joins: list[JoinReportPort]
    read_gaps: ReadGaps | None = None
    comparison: Literal["ordered_lines_v1"] | None = None
    tables: list[TablePort] = Field(default_factory=list)


class GroundingStats(_Port):
    atoms: int = Field(ge=0)
    localized: int = Field(ge=0)
    unlocalized: int = Field(ge=0)
    clipped: int = Field(ge=0)


class GroundOut(_Port):
    grounding: GroundingStats
    violations: list[str] = Field(default_factory=list)
    coverage: dict[str, dict[str, dict[str, int]]] = Field(default_factory=dict)


class SchemaPin(_Port):
    source: Literal["registry", "template", "inline"]
    id: str | None = None
    name: str | None = None
    version: int | None = None
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")


class SkillUse(_Port):
    """FR-30.2 selection record: the pinned skill (if any), the narrowed tools and fallback reasons."""

    skill: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_]{2,63}@[0-9]{1,4}$")
    digest: str | None = Field(default=None, pattern=r"^sha256:[0-9a-f]{64}$")
    locale: Literal["zh-CN", "en"] | None = None
    tools: list[str] = Field(max_length=32)
    reasons: list[str] = Field(max_length=64)
    candidates: list[str] = Field(max_length=200)


class MemoryUse(_Port):
    """FR-29.3 read record: the snapshot facts, what was applied, refused, excluded or cut by top-k."""

    mode: Literal["on", "off"]
    facts: dict[str, str] = Field(default_factory=dict, max_length=5)
    entries: list[dict[str, Any]] = Field(default_factory=list, max_length=20)
    applied: list[dict[str, str]] = Field(default_factory=list, max_length=20)
    refused: list[dict[str, str]] = Field(default_factory=list, max_length=20)
    excluded: list[dict[str, str]] = Field(default_factory=list, max_length=500)
    elided: list[str] = Field(default_factory=list, max_length=500)
    fallback: str | None = None


class FieldCoverage(_Port):
    # At most 200 chunks x 3 providers x 2 passes x 2,000 parsed proposals.
    proposed: int = Field(strict=True, ge=0, le=2_400_000)
    grounded: int = Field(strict=True, ge=0)
    normalized: int = Field(strict=True, ge=0)
    selected: bool = Field(strict=True)
    conflict: bool = Field(strict=True)

    @model_validator(mode="after")
    def _counts(self) -> FieldCoverage:
        if not self.normalized <= self.grounded <= self.proposed:
            raise ValueError("inconsistent observation counts")
        if (self.selected and not self.normalized) or (self.conflict and self.grounded < 2):
            raise ValueError("unsupported coverage outcome")
        return self


class ContractCoverage(_Port):
    contract_no: FieldCoverage | None = None
    amount: FieldCoverage | None = None
    sign_date: FieldCoverage | None = None


class ExtractionSummary(_Port):
    contract_coverage: ContractCoverage | None = None
    schema_pin: SchemaPin
    providers: list[str] = Field(min_length=1, max_length=3)
    arrays: dict[str, dict[str, Any]]
    chunks: int = Field(ge=0)
    calls: list[dict[str, Any]]
    failed_chunks: list[dict[str, Any]]
    rejected: list[dict[str, Any]] = Field(max_length=200)
    warnings: list[str] = Field(max_length=50)
    reasks: int = Field(ge=0, le=1)
    usage: dict[str, int]
    context_assembly: list[dict[str, Any]] = Field(default_factory=list, max_length=200)
    skill: SkillUse | None = None
    memory: MemoryUse | None = None


class ExtractOut(_Port):
    body_route: routing.Decision | None = None
    split: SplitResult | None = None
    template_route: TemplateRoute | None = None
    fields: list[dict[str, Any]]
    extraction: ExtractionSummary | None = None
    instruction_like_atoms: list[str]
    denied_document_tools: list[str]


# Leave room for both neighbouring lines in the default 50-hit evidence receipt.
SOURCE_GROUP_SIZE = 16


class ReviewTarget(_Port):
    source_atoms: list[str] | None = Field(default=None, min_length=1, max_length=SOURCE_GROUP_SIZE)
    target: str
    atom_id: str | None = None
    field: str | None = None
    page_index: int | None = None
    reasons: list[str] = Field(min_length=1)

    @model_validator(mode="after")
    def _source_group(self) -> ReviewTarget:
        if "OCR_SOURCE_CONFLICT" in self.reasons and (
            self.reasons[0] != "OCR_SOURCE_CONFLICT"
            or not self.target.startswith("page:")
            or not self.target[5:].isdecimal()
        ):
            raise ValueError("invalid source conflict target")
        if self.source_atoms is not None and (
            self.reasons[0] != "OCR_SOURCE_CONFLICT"
            or self.source_atoms[0] != self.atom_id
            or len(set(self.source_atoms)) != len(self.source_atoms)
        ):
            raise ValueError("invalid conflict evidence group")
        return self


class DriftFeatures(_Port):
    source: str
    layouts: list[str]
    language: str
    model_lineages: list[str]
    policy_version: str


class DriftOut(_Port):
    features: DriftFeatures
    auto_accept_allowed: bool
    auto_repair_allowed: bool
    reasons: list[str]
    baseline_id: str | None
    window: dict[str, Any] | None


class VerifyOut(_Port):
    reviews: list[ReviewTarget]
    candidates_without_native_score: int = Field(ge=0)
    coverage: dict[str, dict[str, Any]]
    auto_accept: Literal[False]
    auto_accept_reason: str
    drift: DriftOut | None = None


class AmountReread(_Port):
    source_candidate_id: str = Field(min_length=1, max_length=40)
    candidate_id: str = Field(min_length=1, max_length=40)
    page_index: int = Field(ge=0)


class RegionalBand(_Port):
    invocation_id: str | None = Field(default=None, min_length=1, max_length=40)
    engine: Literal["E10"] | None = None

    @model_validator(mode="after")
    def local_proof(self) -> RegionalBand:
        if (self.engine == "E10") != bool(self.invocation_id):
            raise ValueError("unbound mobile band")
        if self.engine == "E10":
            from omniocr.repair.mobile_band import valid_roi

            if (
                not valid_roi(self.roi)
                or len(set(self.candidate_ids)) != len(self.candidate_ids)
                or any(not key or len(key) > 40 for key in self.candidate_ids)
            ):
                raise ValueError("invalid mobile band")
        return self

    digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    page_index: int = Field(ge=0)
    atom_id: str = Field(min_length=1, max_length=128)
    candidate_ids: list[str] = Field(min_length=1, max_length=32)
    roi: list[int] = Field(min_length=4, max_length=4)


class SigningBand(RegionalBand):
    @model_validator(mode="after")
    def bounded(self) -> SigningBand:
        x, y, r, b = self.roi
        if x != 0 or r <= 0 or not 0 <= y < b <= y + MAX_BAND_HEIGHT or r * (b - y) > MAX_BAND_PIXELS:
            raise ValueError("invalid signing ROI")
        if len(set(self.candidate_ids)) != len(self.candidate_ids) or any(
            not c or len(c) > 40 for c in self.candidate_ids
        ):
            raise ValueError("invalid signing candidate references")
        return self


class RegionalStop(_Port):
    engine: Literal["E10"] | None = None
    page_index: int = Field(ge=0, strict=True)
    role: Literal["amount", "sign_date"]
    reason: Literal[
        "region_size",
        "region_memory",
        "region_disabled",
        "region_budget",
        "region_uncertain",
        "region_unavailable",
    ]


class RepairLimits(_Port):
    """Distinct unresolved diagnoses by the first dispatch limit encountered."""

    agent: int = Field(ge=0, strict=True)
    job: int = Field(ge=0, strict=True)
    page: int = Field(ge=0, strict=True)
    region: int = Field(ge=0, strict=True)
    deadline: int = Field(ge=0, strict=True)


class GapPage(_Port):
    """Distinct coverage gaps, not OCR confidence or tool calls."""

    page_index: int = Field(ge=0, strict=True)
    total: int = Field(gt=0, strict=True)
    tried: int = Field(ge=0, strict=True)
    recovered: int = Field(ge=0, strict=True)
    retried: int = Field(ge=0, strict=True)
    recovered_on_retry: int = Field(ge=0, strict=True)

    @model_validator(mode="after")
    def valid_counts(self) -> GapPage:
        if not (
            self.recovered_on_retry <= self.recovered <= self.tried <= self.total
            and self.recovered_on_retry <= self.retried <= self.tried
            and self.recovered - self.recovered_on_retry <= self.tried - self.retried
        ):
            raise ValueError("inconsistent coverage gap counts")
        return self


class GapCoverage(_Port):
    pages: list[GapPage] = Field(min_length=1, max_length=2000)

    def check_totals(self, diagnoses: int, attempts: int, accepted: int) -> None:
        indices = [page.page_index for page in self.pages]
        total = sum(page.total for page in self.pages)
        recovered = sum(page.recovered for page in self.pages)
        if (
            indices != sorted(set(indices))
            or total > diagnoses
            or recovered > accepted
            or total - recovered > diagnoses - accepted
            or sum(page.tried + page.retried for page in self.pages) + accepted - recovered > attempts
        ):
            raise ValueError("inconsistent coverage gap totals")


class RepairOut(_Port):
    gap_coverage: GapCoverage | None = None
    limited: RepairLimits | None = None
    regional_stops: list[RegionalStop] = Field(default_factory=list, max_length=16)
    date_bands: list[SigningBand] = Field(default_factory=list, max_length=8)
    price_bands: list[RegionalBand] = Field(default_factory=list, max_length=8)
    body_route: routing.Decision | None = None
    written_rereads: list[AmountReread] = Field(default_factory=list)
    format_rereads: list[AmountReread] = Field(default_factory=list)
    name_rereads: list[AmountReread] = Field(default_factory=list)
    amount_rereads: list[AmountReread] = Field(default_factory=list)
    diagnoses: int = Field(ge=0)
    attempts: int = Field(ge=0)
    accepted: int = Field(ge=0)
    exit_reason: Literal[
        "no_diagnoses",
        "evidence_sufficient",
        "no_improvement",
        "budget_exhausted",
        "unrecoverable",
        "human_review",
        "deadline",
    ]
    record_artifact_id: str
    repaired_ir_artifact_id: str | None
    repaired_ir_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    fields: list[dict[str, Any]] | None
    verification: VerifyOut | None

    @model_validator(mode="after")
    def valid_limits(self) -> RepairOut:
        if self.gap_coverage:
            self.gap_coverage.check_totals(self.diagnoses, self.attempts, self.accepted)
        if self.limited and not 0 < sum(self.limited.model_dump().values()) <= self.diagnoses - self.accepted:
            raise ValueError("invalid unresolved diagnosis counts")
        return self


class FinalizeOut(_Port):
    committed: bool


PORTS: dict[str, type[_Port]] = {
    "inspect": InspectOut,
    "render": RenderOut,
    "recognize": RecognizeOut,
    "reconcile": ReconcileOut,
    "ground": GroundOut,
    "extract": ExtractOut,
    "verify": VerifyOut,
    "repair": RepairOut,
    "finalize": FinalizeOut,
}


class InvalidHandoff(ValueError):
    def __init__(self, stage: str, detail: str) -> None:
        super().__init__(f"{stage}: {detail}")
        self.stage = stage


def check_port(stage: str, payload: dict[str, Any]) -> dict[str, Any]:
    port = PORTS.get(stage)
    if port is None:
        raise InvalidHandoff(stage, "no port registered")
    try:
        result = port.model_validate(payload).model_dump(mode="json", exclude_none=False)
        if stage == "recognize":
            for page, entries in result["engines"].items():
                for engine, entry in entries.items():
                    if "receipt_version" not in payload["engines"][page][engine]:
                        entry.pop("receipt_version", None)
                    elif (
                        entry["receipt_version"] != 2
                        or entry["status"] != "ok"
                        or not entry["evidence_sha256"]
                    ):
                        raise InvalidHandoff(stage, "incomplete OCR receipt")
                    if "evidence_sha256" not in payload["engines"][page][engine]:
                        entry.pop("evidence_sha256", None)
        for key in ("body_votes", "body_route"):
            if key not in payload:
                result.pop(key, None)
        if stage == "inspect" and "office_pdf" not in payload:
            result.pop("office_pdf", None)
        # Preserve the exact wire shape of revisions recorded before transcript comparison.
        if stage == "reconcile":
            for key in ("comparison", "read_gaps"):
                if key not in payload:
                    result.pop(key, None)
        if (
            stage == "extract"
            and result.get("extraction")
            and "contract_coverage" not in payload["extraction"]
        ):
            result["extraction"].pop("contract_coverage", None)
        if stage == "repair":
            for key in ("limited", "gap_coverage"):
                if key not in payload:
                    result.pop(key, None)
        return result
    except ValidationError as exc:
        first = exc.errors()[0]
        raise InvalidHandoff(stage, f"{'.'.join(map(str, first['loc']))}: {first['type']}") from exc


@functools.cache
def schema_digest() -> str:
    body = {k: v.model_json_schema() for k, v in sorted(PORTS.items())}
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
