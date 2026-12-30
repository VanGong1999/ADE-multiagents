"""Rule-based field extraction over the IR (no model, no tool authority) and risk heuristics."""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from omniocr.domain.evidence import EvidenceRef
from omniocr.domain.ir import Atom, DocumentRevision

SEPARATORS = "：:"
INSTRUCTION_PATTERNS = [
    re.compile(r"ignore (all )?(previous|prior) instructions", re.IGNORECASE),
    re.compile(r"忽略(之前|以上|先前)的?(所有)?(规则|指令)"),
    re.compile(r"(系统指令|system prompt)", re.IGNORECASE),
    re.compile(r"\b(egress\.[a-z]+|net\.fetch|shell|exec|eval)\b", re.IGNORECASE),
]
TOOL_MENTION = re.compile(r"\b(egress\.deepseek|net\.fetch|revision\.commit|review\.open|ocr\.recognize)\b")


class FieldSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")
    aliases: list[str] = Field(min_length=1, max_length=10)
    type: str = Field(default="string", pattern=r"^(string|date|amount|identifier)$")
    critical: bool = False
    required: bool = False


class FieldValue(BaseModel):
    name: str
    raw: str | None
    normalized: str | None
    type: str
    critical: bool
    evidence: list[EvidenceRef]
    p_correct: float | None = None
    disposition: str
    reasons: list[str]


def is_instruction_like(text: str) -> bool:
    return any(p.search(text) for p in INSTRUCTION_PATTERNS)


def proposed_tools(text: str) -> list[str]:
    """Tool names that document text tries to invoke. They are data and will be denied by the broker."""
    return sorted(set(TOOL_MENTION.findall(text)))


def normalize(value: str, ftype: str) -> tuple[str | None, list[str]]:
    v = value.strip()
    if ftype == "date":
        m = re.fullmatch(r"(\d{4})[-/年.](\d{1,2})[-/月.](\d{1,2})日?", v)
        if not m:
            return None, ["DATE_UNPARSEABLE"]
        try:
            return date(int(m[1]), int(m[2]), int(m[3])).isoformat(), []
        except ValueError:
            return None, ["DATE_INVALID"]
    if ftype == "amount":
        cleaned = v.lstrip("¥￥$ ").replace(",", "").replace("，", "")
        try:
            d = Decimal(cleaned)
        except InvalidOperation:
            return None, ["AMOUNT_UNPARSEABLE"]
        if not re.fullmatch(r"[¥￥$]?\s?\d{1,3}(,\d{3})*(\.\d+)?|[¥￥$]?\s?\d+(\.\d+)?", v):
            return str(d), ["AMOUNT_FORMAT_SUSPICIOUS"]
        return str(d), []
    if ftype == "identifier":
        return (
            (v, []) if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9\-_/]{1,63}", v) else (None, ["IDENTIFIER_FORMAT"])
        )
    return v, []


def extract_fields(
    rev: DocumentRevision, specs: list[FieldSpec], page_artifacts: dict[int, str]
) -> list[FieldValue]:
    lines = [a for p in rev.pages for a in p.atoms if a.is_text_unit]
    out: list[FieldValue] = []
    for spec in specs:
        hits: list[tuple[Atom, int]] = []
        for ln in lines:
            for alias in spec.aliases:
                idx = ln.text.find(alias)
                if idx < 0:
                    continue
                rest = idx + len(alias)
                while rest < len(ln.text) and ln.text[rest] in SEPARATORS + " ":
                    rest += 1
                if rest < len(ln.text):
                    hits.append((ln, rest))
                break
        if not hits:
            out.append(
                FieldValue(
                    name=spec.name,
                    raw=None,
                    normalized=None,
                    type=spec.type,
                    critical=spec.critical,
                    evidence=[],
                    disposition="missing",
                    reasons=["FIELD_NOT_FOUND"]
                    + (["REQUIRED_FIELD_MISSING"] if spec.required else [])
                    + (["CRITICAL_FIELD_REQUIRES_REVIEW"] if spec.critical else []),
                )
            )
            continue
        reasons: list[str] = []
        if len({ln.text[pos:].strip() for ln, pos in hits}) > 1:
            reasons.append("FIELD_CONFLICT")
        ln, pos = hits[0]
        raw = ln.text[pos:].strip()
        start = pos + (len(ln.text[pos:]) - len(ln.text[pos:].lstrip()))
        norm, norm_reasons = normalize(raw, spec.type)
        reasons += norm_reasons
        assert ln.text_span is not None
        span = (ln.text_span[0] + start, ln.text_span[0] + start + len(raw))
        ev = EvidenceRef(
            document_id=rev.document_id,
            revision=rev.revision,
            page_index=ln.page_index,
            atom_id=ln.atom_id,
            source_sha256=rev.source_sha256,
            candidate_id=ln.candidate_ids[0] if ln.candidate_ids else None,
            artifact_id=page_artifacts.get(ln.page_index, ""),
            transform_chain_id=None,
            text_span=span,
            text_stream_id=rev.text_stream_id,
            polygon=ln.polygon,
            granularity=ln.granularity,
            localization=ln.localization,
            error_bound_px=ln.error_bound_px,
        )
        if ln.localization == "unavailable":
            reasons.append("MISSING_GEOMETRY")
        if spec.critical:
            reasons.append("CRITICAL_FIELD_REQUIRES_REVIEW")
        disposition = "needs_review" if reasons else "provisional"
        out.append(
            FieldValue(
                name=spec.name,
                raw=raw,
                normalized=norm,
                type=spec.type,
                critical=spec.critical,
                evidence=[ev],
                disposition=disposition,
                reasons=reasons,
            )
        )
    return out


def parse_specs(raw: list[dict[str, Any]]) -> list[FieldSpec]:
    return [FieldSpec.model_validate(r) for r in raw]
