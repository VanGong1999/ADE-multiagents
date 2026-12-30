"""Hybrid extraction engine (FR-17.1–17.7).

Flow per chunk and provider: propose → strict parse → normalize → ground. Then per field: agreeing
grounded proposals merge (their sources are listed), disagreeing ones are a conflict that gets one bounded
re-ask with a narrowed context; anything still uncertain goes to review — a value is never invented to
satisfy a constraint. Derivations are recomputed with Decimal and only check or fill gaps; they never
overwrite an observed value. Arrays are merged by the schema's business key; duplicate keys at different
locations stay separate items. A failed chunk is reported, never silently dropped."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from decimal import Decimal, InvalidOperation
from typing import Any

from omniocr.domain.amount import suspect_amount_atoms
from omniocr.domain.evidence import EvidenceRef
from omniocr.domain.ir import DocumentRevision
from omniocr.extraction.cny import (
    MISMATCH,
    TAX_MISMATCH,
    UNREADABLE,
    check_amounts,
    financial_amount,
    is_words_observation,
)
from omniocr.extraction.context import Chunk, chunk, units_of
from omniocr.extraction.contract_price import AGREEMENT_SCOPE, GROSS_ROLES, WORDS_ONLY, pricing_formula
from omniocr.extraction.grounding import Grounded, GroundingContext, ground
from omniocr.extraction.invoice_reference import REFERENCE
from omniocr.extraction.long_tables import TableIndex, index_tables, item_row_flags
from omniocr.extraction.normalize import NORMALIZER_VERSION, Norm, check_constraints, normalize, same_value
from omniocr.extraction.parse import Proposal, ReplyRejected, parse_reply
from omniocr.extraction.providers import ExtractionProvider, ProposeEnv, Reply
from omniocr.extraction.signing import (
    COMPACT_DAY,
    ISOLATED_HEADING,
    SIGNING_LABEL,
    compact_signing_day,
    date_heading,
)
from omniocr.schema.compiler import CompiledField, CompiledSchema

MAX_REASKS = 1
MAX_CHUNKS = 200

Caller = Callable[[ExtractionProvider, Chunk, tuple[str, ...]], Reply]


@dataclass
class Observation:
    proposal: Proposal
    norm: Norm
    grounded: Grounded

    @property
    def supported(self) -> bool:
        return self.grounded.supported and REFERENCE not in self.grounded.reasons


@dataclass
class RunLog:
    chunks: int = 0
    calls: list[dict[str, Any]] = field(default_factory=list)
    failed_chunks: list[dict[str, Any]] = field(default_factory=list)
    rejected: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    reasks: int = 0
    usage: dict[str, int] = field(default_factory=dict)
    contract_coverage: dict[str, dict[str, int | bool]] = field(default_factory=dict)


@dataclass
class Extraction:
    fields: list[dict[str, Any]]
    arrays: dict[str, dict[str, Any]]
    log: RunLog
    schema_digest: str


def _agrees(a: Observation, b: Observation, f: CompiledField) -> bool:
    return same_value(a.norm, b.norm, f) or (
        a.norm.value is None and b.norm.value is None and a.grounded.raw == b.grounded.raw
    )


def _location(ref: EvidenceRef) -> tuple[Any, ...]:
    """A repeated request or another extractor reading the same range is not a new occurrence."""
    return (ref.document_id, ref.revision, ref.page_index, ref.text_stream_id, ref.text_span or ref.atom_id)


_PARTY_CUES = {"sign_date": "DATE_SIGNATORY_ONLY", "contract_no": "CONTRACT_NUMBER_PARTY_ONLY"}


def _field_value(
    f: CompiledField,
    path: str,
    chosen: Observation | None,
    alternatives: list[Observation],
    reasons: list[str],
    item: dict[str, Any] | None = None,
) -> dict[str, Any]:
    sem = f.semantics
    inferred = chosen is not None and not chosen.supported and not sem.evidence_required and chosen.norm.ok
    if chosen is None:
        disposition = "missing"
    elif inferred:
        disposition = "needs_review"
        reasons = [r for r in reasons if r != "UNSUPPORTED_NO_EVIDENCE"] + ["INFERRED_VALUE"]
    elif not chosen.supported:
        disposition = "unsupported"
    else:
        disposition = "needs_review" if reasons else "provisional"
    out: dict[str, Any] = {
        "name": path,
        "path": path,
        "schema_path": f.path,
        "raw": chosen.grounded.raw if chosen and chosen.supported else None,
        "normalized": chosen.norm.value if chosen and chosen.supported else None,
        "type": f.type,
        "critical": sem.critical,
        "unit": sem.unit,
        "role": sem.role,
        "evidence": [e.model_dump(mode="json") for e in chosen.grounded.evidence]
        if chosen and chosen.supported
        else [],
        "p_correct": None,
        "disposition": disposition,
        "reasons": sorted(set(reasons)),
        "provenance": None,
        "sources": sorted(
            {
                o.proposal.provider
                for o in alternatives
                if o.supported and chosen and chosen.supported and _agrees(chosen, o, f)
            }
        ),
        "alternatives": [],
    }
    if chosen is not None and chosen.supported:
        out["provenance"] = {
            "kind": chosen.grounded.kind,
            "normalizer": "compact_signing_day_v1"
            if COMPACT_DAY in chosen.norm.reasons
            else "cny_capitals_v1"
            if WORDS_ONLY in chosen.grounded.reasons
            else sem.normalizer
            if f.type == "string"
            else f.type,
            "normalizer_version": NORMALIZER_VERSION,
            "input": chosen.grounded.raw,
            "precision": chosen.norm.precision,
            "label": chosen.grounded.label,
        }
    elif inferred and chosen is not None:
        out["normalized"] = chosen.norm.value
        out["provenance"] = {"kind": "inferred", "provider": chosen.proposal.provider}
    elif chosen is not None:
        out["unsupported_value"] = chosen.proposal.value[:200]
    distinct = {}
    primary = (
        {(_location(ref), chosen.grounded.raw) for ref in chosen.grounded.evidence}
        if chosen and chosen.supported
        else set()
    )
    for o in alternatives:
        if not o.grounded.supported or (o is chosen and chosen.supported):
            continue
        for ref in o.grounded.evidence:
            if (_location(ref), o.grounded.raw) in primary:
                continue
            key = (o.norm.value, o.grounded.raw, _location(ref))
            if key not in distinct:
                distinct[key] = {
                    "value": o.norm.value,
                    "raw": o.grounded.raw,
                    "atom_id": ref.atom_id,
                    "citation": ref.model_dump(mode="json"),
                    "provider": o.proposal.provider,
                    **({"party_only": True} if _PARTY_CUES.get(f.path) in o.grounded.reasons else {}),
                    **(
                        {"invoice_reference": REFERENCE in o.grounded.reasons} if REFERENCE in reasons else {}
                    ),
                }
    options = list(distinct.values())
    if len(options) > 10:
        # Retain one example per competing reading before repeated occurrences.
        # The complete revision still holds every cited source atom.
        first: list[dict[str, Any]] = []
        repeats: list[dict[str, Any]] = []
        seen = {(out["normalized"], out["raw"])}
        for option in options:
            identity = (option["value"], option["raw"])
            (repeats if identity in seen else first).append(option)
            seen.add(identity)
        options = first + repeats
        if "FIELD_CONFLICT" in reasons:
            out["reasons"] = sorted({*out["reasons"], "ALTERNATIVES_TRUNCATED"})
    out["alternatives"] = options[:10]
    if item is not None:
        out["item"] = item
    return out


def _price_witness(f: CompiledField, group: list[Observation], ctx: GroundingContext) -> Observation:
    """An earlier bare price cannot hide contrary printed words on a later page."""
    if not group[0].norm.ok:
        return group[0]
    unique: dict[tuple[Any, ...], Observation] = {}
    for o in group:
        for i, ev in enumerate(o.grounded.evidence):
            key = _location(ev)
            if key in unique:
                continue
            if i == 0:
                unique[key] = o
            else:
                refs = list(o.grounded.evidence)
                refs.insert(0, refs.pop(i))
                unique[key] = replace(o, grounded=replace(o.grounded, evidence=refs))
    if len(unique) < 2:
        return group[0]
    observations = list(unique.values())
    probes: list[dict[str, Any]] = [
        {
            "name": f.path,
            "type": f.type,
            "unit": f.semantics.unit,
            "normalized": o.norm.value,
            "reasons": [],
            "evidence": [o.grounded.evidence[0].model_dump(mode="json")],
        }
        for o in observations
    ]
    check_amounts(ctx, probes)

    def risk(index: int) -> int:
        check = probes[index]
        reasons = check["reasons"]
        if MISMATCH in reasons or TAX_MISMATCH in reasons:
            return 3
        if UNREADABLE in reasons or AGREEMENT_SCOPE in reasons or "AMOUNT_CLAUSE_CONTINUES" in reasons:
            return 2
        if WORDS_ONLY in observations[index].grounded.reasons:
            return -1
        return int("cny_check" in check)

    return observations[max(range(len(observations)), key=risk)]


def _isolated_heading(supported: list[Observation], ctx: GroundingContext) -> Observation | None:
    """Choose the diagnostic anchor when repeated unreadable signatures drown out a lone heading."""
    if any(o.norm.ok or "DATE_UNPARSEABLE" not in o.norm.reasons for o in supported):
        return None
    pages = {e.page_index for o in supported for e in o.grounded.evidence}
    if len(pages) < 2:
        return None
    labels: Counter[int] = Counter()
    for atom in ctx.atoms.values():
        if atom.kind == "line" and atom.page_index in pages and atom.text:
            labels[atom.page_index] += len(SIGNING_LABEL.findall(atom.text))
    if not any(n > 1 for n in labels.values()):
        return None
    singles = [i for i, n in labels.items() if n == 1]
    if len(singles) != 1:
        return None
    for o in supported:
        if len(o.grounded.evidence) != 1 or o.grounded.reasons or not o.grounded.raw:
            continue
        ref = o.grounded.evidence[0]
        line = ctx.atoms.get(ref.atom_id)
        if (
            ref.page_index == singles[0]
            and line
            and line.kind == "line"
            and line.text
            and line.polygon
            and line.localization == "native"
            and date_heading(line.text, o.grounded.raw)
        ):
            return o
    return None


def _decide(
    f: CompiledField, obs: list[Observation], ctx: GroundingContext | None = None
) -> tuple[Observation | None, list[str]]:
    """Pick the supported value when all supported observations agree; otherwise report a conflict."""
    supported = [o for o in obs if o.supported]
    if not supported:
        best = obs[0] if obs else None
        reasons = sorted({r for o in obs for r in o.grounded.reasons})
        return best, reasons
    if f.path == "sign_date" and f.type == "date":
        # Same-day readings coalesce. Cite the conventional spelling first.
        supported.sort(key=lambda o: "DATE_SEPARATOR_VARIANT" in o.norm.reasons)
    by_value: dict[tuple[str, str | Decimal | None], list[Observation]] = {}
    for o in supported:
        v = o.norm.value
        if v is None:
            key: tuple[str, str | Decimal | None] = ("unparsed", o.grounded.raw)
        elif f.type in ("number", "integer"):
            key = ("number", Decimal(v))
        else:
            key = ("text", v)
        by_value.setdefault(key, []).append(o)

    def support(group: list[Observation]) -> tuple[int, int, int]:
        # A header copied across independent page renders is stronger review context than
        # repeated references on one page. It is never an independent OCR lineage.
        locations = {_location(ref) for o in group for ref in o.grounded.evidence}
        pages = {ref.page_index for o in group for ref in o.grounded.evidence}
        return (-len(pages), -len({o.proposal.provider for o in group}), -len(locations))

    cue = _PARTY_CUES.get(f.path) if ctx and ctx.labels.purchase_contract else None

    def identity_rank(o: Observation) -> tuple[bool, ...]:
        # Rank full, supported document values ahead of a party's own value.
        # Month precision cannot displace a complete date. Keep every warning.
        return (
            not o.norm.ok,
            o.norm.precision == "month",
            cue in o.grounded.reasons,
            bool(o.grounded.reasons or o.norm.reasons),
        )

    if cue:
        for group in by_value.values():
            group.sort(key=identity_rank)
    groups = sorted(by_value.values(), key=support)
    # Keep all disagreements in review. Never let an unreadable heading suppress an
    # explicit, supported contract total with its own literal citation.
    # Prefer a single explicit amendment over unparseable historical fragments.
    # Never settle competing numeric prices or discard the old citations.
    if f.path == "amount" and f.semantics.unit == "CNY" and len(groups) > 1:
        numeric = [g for g in groups if g[0].norm.ok]
        if len(numeric) == 1 and numeric[0][0].grounded.label == "合同总金额变更为":
            groups.sort(key=lambda g: g is not numeric[0])
    # Rank grounded contract IDs and signing dates. Frequency alone can
    # promote repeated invalid header text. Keep all disagreements in review.
    format_conflict = False
    if len(groups) > 1 and (
        (f.path == "contract_no" and f.semantics.normalizer in ("identifier", "contract_code_v1"))
        or (f.path == "sign_date" and f.type == "date")
        or (
            f.path == "amount"
            and f.type == "number"
            and f.semantics.unit == "CNY"
            and any(o.grounded.label in GROSS_ROLES and o.norm.ok for o in supported)
        )
    ):

        def incomplete(group: list[Observation]) -> bool:
            reading = group[0]
            if f.path == "amount":
                # A complete amount on the opening page remains a competing
                # reading even if an annex uses a more specific heading.
                return not any(o.norm.ok and not o.norm.reasons and not o.grounded.reasons for o in group)
            return not reading.norm.ok or bool(reading.norm.reasons or reading.grounded.reasons)

        if cue:
            groups.sort(key=lambda group: identity_rank(group[0]))
        elif f.path == "sign_date":
            # An intact calendar value with a visible format warning should
            # remain ahead of unreadable fragments in the review queue.
            groups.sort(key=lambda group: not group[0].norm.ok)

        def rank(group: list[Observation]) -> int:
            if not incomplete(group):
                return 0
            reading = group[0]
            if reading.norm.reasons == ("DATE_SEPARATOR_VARIANT",) and not reading.grounded.reasons:
                return 1
            return 2

        groups.sort(key=rank)
        format_conflict = not incomplete(groups[0]) and any(
            not g[0].norm.ok or g[0].norm.reasons for g in groups[1:]
        )
    if (
        len(groups) > 1
        and ctx
        and ctx.labels.purchase_contract
        and f.path == "amount"
        and f.type == "number"
        and f.semantics.unit == "CNY"
        and not any(o.norm.ok for o in supported)
    ):
        # Repeated prose can outrank the actual figures on document frequency.
        # Preserve the conflict, but open review on the split digits first.
        groups.sort(
            key=lambda group: (
                not any(
                    o.grounded.label in GROSS_ROLES and "AMOUNT_FRAGMENTED_DIGITS" in o.norm.reasons
                    for o in group
                )
            )
        )
    chosen = groups[0][0]
    if (
        ctx
        and ctx.labels.purchase_contract
        and f.path == "amount"
        and f.type == "number"
        and f.semantics.unit == "CNY"
    ):
        chosen = _price_witness(f, groups[0], ctx)
    heading = (
        _isolated_heading(supported, ctx)
        if len(groups) > 1
        and ctx
        and ctx.labels.purchase_contract
        and f.path == "sign_date"
        and f.type == "date"
        else None
    )
    if heading:
        chosen = heading
    reasons = list(chosen.grounded.reasons) + list(chosen.norm.reasons)
    if heading:
        reasons.append(ISOLATED_HEADING)
    if format_conflict:
        reasons.append("ALTERNATIVE_FORMAT")
    references = [o for o in obs if REFERENCE in o.grounded.reasons]
    if references:
        reasons.append(REFERENCE)
    if len(groups) > 1 or any(not _agrees(chosen, o, f) for o in references):
        reasons.append("FIELD_CONFLICT")
    return chosen, reasons


class ExtractionEngine:
    def __init__(
        self, schema: CompiledSchema, providers: list[ExtractionProvider], max_chars: int = 8000
    ) -> None:
        if not providers:
            raise ValueError("at least one provider")
        self.schema = schema
        self.providers = providers
        self.max_chars = max_chars
        self.fields = schema.by_path()

    def run(
        self,
        rev: DocumentRevision,
        page_artifacts: dict[int, str],
        env: ProposeEnv,
        call: Caller | None = None,
    ) -> Extraction:
        log = RunLog()
        caller: Caller = call or (lambda p, ch, focus: p.propose(ch, self.schema, env, focus))
        chunks = chunk(units_of(rev), self.max_chars)
        if len(chunks) > MAX_CHUNKS:
            raise ValueError(f"document needs {len(chunks)} chunks (limit {MAX_CHUNKS})")
        log.chunks = len(chunks)
        gctx = GroundingContext.build(rev, page_artifacts, self.schema)
        obs: list[Observation] = []
        for ch in chunks:
            for p in self.providers:
                obs += self._call(caller, p, ch, (), gctx, log)
        scalars, items = self._split(obs)
        # bounded re-ask (FR-17.6): conflicting or unsupported critical scalars, narrowed to cited chunks
        focus = self._needs_reask(scalars)
        remote_or_model = [p for p in self.providers if p.provider_id != "rules"]
        if focus and remote_or_model and log.reasks < MAX_REASKS:
            # Citations are validated within their originating chunk. Never
            # broadcast an uncited proposal to unrelated chunks.
            origins = {path: {o.proposal.chunk for o in scalars[path]} for path in focus}
            for ch in chunks:
                requested = tuple(sorted(path for path, indices in origins.items() if ch.index in indices))
                if not requested:
                    continue
                log.reasks = 1
                for p in remote_or_model:
                    extra = self._call(caller, p, ch, requested, gctx, log)
                    for o in extra:
                        if o.proposal.item_index is None:
                            scalars.setdefault(o.proposal.schema_path, []).append(o)
        fields = self._scalars(scalars, log, gctx)
        tables = index_tables(rev)
        arrays, item_fields = self._arrays(items, tables)
        fields += item_fields
        # Re-extraction can rename the field. Anchor the hold to its evidence before arithmetic.
        flagged = suspect_amount_atoms(rev)
        if flagged:
            for value in fields:
                holds = {
                    flagged[key]
                    for ev in value["evidence"]
                    if (key := (ev["page_index"], ev["atom_id"])) in flagged
                }
                # Reordering the primary citation must not clear a digit hold
                # on an equivalent reading, even beyond the display limit.
                if value["type"] == "number" and value.get("normalized") is not None:
                    amount = Decimal(value["normalized"])
                    holds.update(
                        flagged[key]
                        for observation in scalars.get(value["name"], [])
                        if observation.supported
                        and observation.norm.value is not None
                        and Decimal(observation.norm.value) == amount
                        for ref in observation.grounded.evidence
                        if (key := (ref.page_index, ref.atom_id)) in flagged
                    )
                if value["type"] == "number" and holds:
                    value.update(
                        normalized=None,
                        disposition="needs_review",
                        reasons=sorted({*value["reasons"], *holds}),
                    )
        check_amounts(gctx, fields)
        self._relations(fields, gctx)
        fields = self._derive(fields)
        if gctx.labels.invoice:
            from omniocr.extraction.invoice import check_invoice

            check_invoice(gctx, tables, fields)
        if gctx.labels.receipt:
            from omniocr.extraction.receipts import check_receipt

            check_receipt(gctx, fields)
        if gctx.labels.purchase_contract:
            # Count parsed observations (including re-asks) before the ten-example
            # display cap. These are neither independent votes nor confidence.
            for row in fields:
                path = row["name"]
                if path not in ("contract_no", "amount", "sign_date"):
                    continue
                observations = scalars.get(path, [])
                supported = [o for o in observations if o.supported]
                log.contract_coverage[path] = {
                    "proposed": len(observations),
                    "grounded": len(supported),
                    "normalized": sum(o.norm.value is not None for o in supported),
                    "selected": row.get("normalized") is not None and bool(row.get("evidence")),
                    "conflict": "FIELD_CONFLICT" in row["reasons"],
                }
        return Extraction(fields, arrays, log, self.schema.digest)

    # ------------------------------------------------------------------ steps

    def _call(
        self,
        caller: Caller,
        p: ExtractionProvider,
        ch: Chunk,
        focus: tuple[str, ...],
        gctx: GroundingContext,
        log: RunLog,
    ) -> list[Observation]:
        reply = caller(p, ch, focus)
        entry: dict[str, Any] = {
            "provider": p.provider_id,
            "chunk": ch.index,
            "focus": list(focus),
            "usage": reply.usage,
        }
        for k, v in reply.usage.items():
            log.usage[k] = log.usage.get(k, 0) + v
        log.warnings += reply.warnings
        if reply.error or reply.raw is None:
            entry["error"] = reply.error or "NO_REPLY"
            log.calls.append(entry)
            log.failed_chunks.append({"provider": p.provider_id, "chunk": ch.index, "error": entry["error"]})
            return []
        try:
            parsed = parse_reply(reply.raw, self.schema, ch.citations, p.provider_id, ch.index)
        except ReplyRejected as exc:
            entry["error"] = f"REPLY_REJECTED:{exc.code}"
            log.calls.append(entry)
            log.failed_chunks.append({"provider": p.provider_id, "chunk": ch.index, "error": entry["error"]})
            return []
        entry.update(proposals=len(parsed.proposals), rejected=len(parsed.rejected))
        log.calls.append(entry)
        log.rejected += [{**r, "provider": p.provider_id, "chunk": ch.index} for r in parsed.rejected]
        log.warnings += parsed.warnings
        out = []
        used_spans: set[tuple[str, int, int]] = set()
        for prop in parsed.proposals:
            if focus and prop.schema_path not in focus:
                log.rejected.append(
                    {
                        "provider": p.provider_id,
                        "chunk": ch.index,
                        "path": prop.schema_path,
                        "reason": "OUTSIDE_REASK_FOCUS",
                    }
                )
                entry["rejected"] += 1
                entry["outside_focus"] = entry.get("outside_focus", 0) + 1
                continue
            f = self.fields[prop.schema_path]
            track_slots = p.provider_id == "rules" and gctx.labels.purchase_contract and f.path in _PARTY_CUES
            g = ground(prop, f, gctx, used_identity_spans=used_spans if track_slots else None)
            if WORDS_ONLY in g.reasons and g.raw and f.type == "number" and f.semantics.unit == "CNY":
                # Only this clause permits conversion of a literal, fully cited spelling.
                # A model-supplied decimal or a written pair cannot enable it.
                if len(g.evidence) == 1 and (amount := financial_amount(g.raw)):
                    out.append(Observation(prop, Norm(amount, check_constraints(amount, f)), g))
                continue
            # a supported value is normalized from the document's text, never from the proposal's spelling
            if (
                f.type == "number"
                and f.semantics.unit == "CNY"
                and g.evidence
                and is_words_observation(gctx, g.evidence[0].atom_id, g.evidence[0].text_span)
            ):
                continue
            source = g.raw if g.supported and g.raw is not None else prop.value
            norm = normalize(source, f)
            if (
                f.path == "sign_date"
                and f.type == "date"
                and gctx.labels.purchase_contract
                and g.kind == "literal"
                and g.supported
                and len(g.evidence) == 1
                and SIGNING_LABEL.fullmatch(g.label or "")
                and (day := compact_signing_day(source))
            ):
                norm = Norm(day, (COMPACT_DAY, *check_constraints(day, f)), "day")
            out.append(Observation(prop, norm, g))
        return out

    @staticmethod
    def _split(obs: list[Observation]) -> tuple[dict[str, list[Observation]], list[Observation]]:
        scalars: dict[str, list[Observation]] = {}
        items: list[Observation] = []
        for o in obs:
            if o.proposal.item_index is None and "[]" not in o.proposal.schema_path:
                scalars.setdefault(o.proposal.schema_path, []).append(o)
            else:
                items.append(o)
        return scalars, items

    def _needs_reask(self, scalars: dict[str, list[Observation]]) -> set[str]:
        out: set[str] = set()
        for path, obs in scalars.items():
            f = self.fields[path]
            chosen, reasons = _decide(f, obs)
            if "FIELD_CONFLICT" in reasons or (
                f.semantics.critical and (chosen is None or not chosen.supported)
            ):
                out.add(path)
        return out

    def _scalars(
        self, scalars: dict[str, list[Observation]], log: RunLog, gctx: GroundingContext
    ) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for f in self.schema.leaves():
            if f.array_path is not None or f.semantics.derivation:
                continue
            obs = scalars.get(f.path, [])
            chosen, reasons = _decide(f, obs, gctx)
            if chosen is None:
                reasons = ["FIELD_NOT_FOUND"] + (["REQUIRED_FIELD_MISSING"] if f.required else [])
                if log.failed_chunks:
                    reasons.append("EXTRACTION_INCOMPLETE")
                reasons += sorted(
                    {f"PROPOSAL_REJECTED:{r['reason']}" for r in log.rejected if r.get("path") == f.path}
                )
            if f.semantics.critical:
                reasons.append("CRITICAL_FIELD_REQUIRES_REVIEW")
            if (
                gctx.labels.purchase_contract
                and f.path == "amount"
                and chosen
                and chosen.supported
                and chosen.norm.value is None
                and pricing_formula(chosen.grounded.raw or "")
            ):
                reasons.append("AMOUNT_PRICING_FORMULA")
            out.append(_field_value(f, f.path, chosen, obs, reasons))
        for f in self.schema.leaves():
            if f.array_path is None and f.semantics.derivation:
                obs = scalars.get(f.path, [])
                chosen, reasons = _decide(f, obs)
                if chosen is None:
                    reasons = ["FIELD_NOT_FOUND"] + (["REQUIRED_FIELD_MISSING"] if f.required else [])
                    if log.failed_chunks:
                        reasons.append("EXTRACTION_INCOMPLETE")
                if f.semantics.critical:
                    reasons.append("CRITICAL_FIELD_REQUIRES_REVIEW")
                out.append(_field_value(f, f.path, chosen, obs, reasons))
        return out

    def _arrays(
        self, items: list[Observation], tables: TableIndex
    ) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
        """Group item proposals into items (provider, chunk, index), then merge across chunks/providers
        by business key. Identical keys at different evidence locations stay separate items. Each item
        carries the table rows its evidence comes from (FR-32.2)."""
        groups: dict[tuple[str, str, int, int], list[Observation]] = {}
        for o in items:
            arr = self.fields[o.proposal.schema_path].array_path or o.proposal.schema_path
            key = (arr, o.proposal.provider, o.proposal.chunk, o.proposal.item_index or 0)
            groups.setdefault(key, []).append(o)
        arrays: dict[str, dict[str, Any]] = {}
        fields: list[dict[str, Any]] = []
        for arr_field in self.schema.arrays():
            arr = arr_field.path
            business_key = arr_field.semantics.key
            merged: list[dict[str, Any]] = []  # {key, atoms, obs: {sub: [Observation]}}
            order = {p.provider_id: i for i, p in enumerate(self.providers)}
            ordered = sorted(groups.items(), key=lambda kv: (kv[0][2], order.get(kv[0][1], 99), kv[0][3]))
            for (a, prov, ch_ix, _ix), obs in ordered:
                if a != arr:
                    continue
                sub: dict[str, list[Observation]] = {}
                for o in obs:
                    sub.setdefault(o.proposal.schema_path, []).append(o)
                atoms = frozenset(
                    a_id for o in obs if o.supported for e in o.grounded.evidence for a_id in [e.atom_id]
                )
                kvals = tuple(
                    next((o.norm.value for o in sub.get(f"{arr}[].{k}", []) if o.supported), None)
                    for k in business_key
                )
                target = None
                for m in merged:
                    if (prov, ch_ix) in m["sources"]:
                        continue  # two items of one reply are never folded together
                    if atoms and m["atoms"] & atoms:
                        target = m  # the same evidence seen by another provider or an overlapping chunk
                        break
                    if business_key and all(kvals) and m["key"] == kvals and not atoms:
                        target = m
                        break
                if target is None:
                    merged.append({"key": kvals, "atoms": set(atoms), "obs": sub, "sources": {(prov, ch_ix)}})
                else:
                    target["sources"].add((prov, ch_ix))
                    target["atoms"] |= atoms
                    for path, lst in sub.items():
                        target["obs"].setdefault(path, []).extend(lst)
            key_counts: dict[tuple[Any, ...], int] = {}
            for m in merged:
                if business_key and all(m["key"]):
                    key_counts[m["key"]] = key_counts.get(m["key"], 0) + 1
            subs = [f for f in self.schema.leaves() if f.array_path == arr]
            rows_seen: dict[tuple[str, int], int] = {}
            for m in merged:
                m["rows"], m["row_reasons"] = item_row_flags(tables, frozenset(m["atoms"]))
                for r in m["rows"]:
                    rows_seen[(r.table_id, r.row)] = rows_seen.get((r.table_id, r.row), 0) + 1
            row_flags: dict[str, int] = {}
            # Keep source ordinals when each item maps unambiguously to a distinct
            # row of one logical table. A row with no readable fields must not move
            # the following amount to an earlier item in JSON or the workbook.
            aligned = (
                len({r.logical_table for m in merged for r in m["rows"]}) == 1
                and all(len(m["rows"]) == 1 for m in merged)
                and len(rows_seen) == len(merged)
            )
            if aligned:
                merged.sort(key=lambda m: m["rows"][0].ordinal)
            for position, m in enumerate(merged):
                idx = m["rows"][0].ordinal if aligned else position
                item_reasons = list(m["row_reasons"])
                if idx != position:
                    item_reasons.append("SOURCE_ROW_GAP")
                if any(rows_seen[(r.table_id, r.row)] > 1 for r in m["rows"]):
                    item_reasons.append("ROW_SPLIT_INTO_ITEMS")
                for code in item_reasons:
                    row_flags[code] = row_flags.get(code, 0) + 1
                if business_key and not all(m["key"]):
                    item_reasons.append("BUSINESS_KEY_INCOMPLETE")
                if business_key and key_counts.get(m["key"], 0) > 1:
                    item_reasons.append("DUPLICATE_BUSINESS_KEY")
                for f in subs:
                    obs = m["obs"].get(f.path, [])
                    if not obs and not f.required:
                        continue
                    chosen, reasons = _decide(f, obs)
                    if chosen is None:
                        reasons = ["FIELD_NOT_FOUND"] + (["REQUIRED_FIELD_MISSING"] if f.required else [])
                    if f.semantics.critical:
                        reasons.append("CRITICAL_FIELD_REQUIRES_REVIEW")
                    fields.append(
                        _field_value(
                            f,
                            f"{arr}[{idx}].{f.name}",
                            chosen,
                            obs,
                            reasons + item_reasons,
                            {
                                "array": arr,
                                "index": idx,
                                "key": [str(k) if k is not None else None for k in m["key"]],
                                "rows": [f"{r.table_id}:r{r.row}" for r in m["rows"]],
                                "logical": [[r.logical_table, r.ordinal] for r in m["rows"]],
                            },
                        )
                    )
            arrays[arr] = {
                "items": len(merged),
                "duplicate_keys": sorted(str(k) for k, n in key_counts.items() if n > 1),
                "incomplete_keys": sum(1 for m in merged if business_key and not all(m["key"])),
                "source_rows": len(rows_seen),
                "items_without_row": sum(1 for m in merged if not m["rows"]),
                "row_flags": dict(sorted(row_flags.items())),
            }
        return arrays, fields

    def _relations(self, fields: list[dict[str, Any]], gctx: GroundingContext) -> None:
        """Schema relation constraints between evidence locations (same row/table/page)."""
        by_path = {f["path"]: f for f in fields}

        def where(f: dict[str, Any]) -> tuple[str | None, int | None, int] | None:
            if not f["evidence"]:
                return None
            atom = gctx.atoms.get(f["evidence"][0]["atom_id"])
            while atom is not None and atom.kind not in ("cell",) and atom.parent_id:
                parent = gctx.atoms.get(atom.parent_id)
                if parent is None or parent.kind not in ("cell", "line"):
                    break
                atom = parent
            if atom is None:
                return None
            if atom.kind == "cell":
                return atom.parent_id, int(atom.attributes.get("row") or 0), atom.page_index
            return None, None, atom.page_index

        for f in fields:
            rels = self.fields[f["schema_path"]].semantics.relations
            if not rels or not f["evidence"]:
                continue
            prefix = f["path"].rsplit(".", 1)[0] + "." if "." in f["path"] else ""
            for kind, other in rels:
                o = by_path.get(prefix + other.rsplit(".", 1)[-1]) if "[]" in other else by_path.get(other)
                if o is None or not o["evidence"]:
                    continue
                a, b = where(f), where(o)
                if a is None or b is None:
                    continue
                ok = {
                    "same_row": a[0] is not None and a[:2] == b[:2],
                    "same_table": a[0] is not None and a[0] == b[0],
                    "same_page": a[2] == b[2],
                    "same_entity": True,
                }[kind]
                if not ok:
                    f["reasons"] = sorted(set(f["reasons"]) | {f"RELATION_VIOLATION:{kind}:{o['path']}"})
                    f["disposition"] = "needs_review"

    def _derive(self, fields: list[dict[str, Any]]) -> list[dict[str, Any]]:
        by_path = {f["path"]: f for f in fields}
        for f in fields:
            cf = self.fields[f["schema_path"]]
            sem = cf.semantics
            if not sem.derivation:
                continue
            base = f["path"].rsplit(".", 1)[0] + "." if "." in f["path"] else ""
            deps = [by_path.get(base + d) for d in sem.derived_from]
            if any(
                d is None or d["normalized"] is None or d["disposition"] in ("missing", "unsupported")
                for d in deps
            ):
                if f["disposition"] == "missing":
                    f["reasons"] = sorted(set(f["reasons"]) | {"DERIVATION_INPUTS_MISSING"})
                continue
            try:
                vals = [Decimal(d["normalized"]) for d in deps if d is not None]
            except InvalidOperation:
                continue
            if sem.derivation == "sum":
                computed = sum(vals, Decimal(0))
            elif sem.derivation == "product":
                computed = Decimal(1)
                for v in vals:
                    computed *= v
            else:
                computed = vals[0] - sum(vals[1:], Decimal(0))
            dep_paths = [base + d for d in sem.derived_from]
            f["derivation"] = {"kind": sem.derivation, "inputs": dep_paths, "computed": format(computed, "f")}
            if f["normalized"] is not None and f["disposition"] != "unsupported":
                if Decimal(f["normalized"]) != computed:
                    f["reasons"] = sorted(set(f["reasons"]) | {"DERIVATION_MISMATCH"})
                    f["disposition"] = "needs_review"
            elif f["disposition"] == "missing":
                f.update(
                    normalized=format(computed, "f"),
                    raw=None,
                    disposition="needs_review",
                    provenance={"kind": "derived", "inputs": dep_paths, "derivation": sem.derivation},
                    reasons=sorted((set(f["reasons"]) - {"FIELD_NOT_FOUND"}) | {"DERIVED_NOT_OBSERVED"}),
                )
        return fields
