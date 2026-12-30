"""Field semantics carried in ``x-omniocr`` (FR-16.3), kept apart from standard validation keywords.

Normalizers and derivations are names from closed allowlists; a schema can never supply code."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

NORMALIZERS = frozenset(
    {"none", "trim", "date_iso", "decimal", "upper", "identifier", "digits", "contract_code_v1"}
)
DERIVATIONS = frozenset({"sum", "difference", "product"})
REGIONS = frozenset({"line", "kv", "table_cell", "heading", "stamp", "signature"})
RELATION_KINDS = frozenset({"same_row", "same_table", "same_entity", "same_page"})
Cardinality = Literal["one", "many"]

_KEYS = {
    "aliases",
    "critical",
    "unit",
    "cardinality",
    "evidence_required",
    "normalizer",
    "key",
    "derived_from",
    "derivation",
    "role",
    "labels_en",
    "regions",
    "relations",
    "context",
}


@dataclass(frozen=True)
class FieldSemantics:
    aliases: tuple[str, ...] = ()
    critical: bool = False
    unit: str | None = None
    cardinality: Cardinality = "one"
    evidence_required: bool = True
    normalizer: str = "none"
    key: tuple[str, ...] = ()  # business key for arrays of objects (merge identity)
    derived_from: tuple[str, ...] = ()
    derivation: str | None = None
    role: str | None = None  # disambiguates look-alike labels, e.g. "sender" vs "recipient"
    labels_en: tuple[str, ...] = ()
    regions: tuple[str, ...] = ()  # candidate region types; empty = any
    relations: tuple[tuple[str, str], ...] = ()  # (kind, other field path)
    # section cues (e.g. 购买方) that own this field's labels when another field shares them
    context: tuple[str, ...] = ()
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def labels(self) -> tuple[str, ...]:
        return self.aliases + self.labels_en


def _strs(v: Any, name: str, max_n: int = 20) -> tuple[str, ...]:
    if v is None:
        return ()
    if (
        not isinstance(v, list)
        or len(v) > max_n
        or not all(isinstance(x, str) and 0 < len(x) <= 64 for x in v)
    ):
        raise ValueError(f"{name} must be a list of at most {max_n} non-empty strings (<=64 chars)")
    return tuple(v)


def parse_semantics(raw: Any, ftype: str) -> FieldSemantics:
    if raw is None:
        return FieldSemantics()
    if not isinstance(raw, dict):
        raise ValueError("x-omniocr must be an object")
    unknown = set(raw) - _KEYS
    if unknown:
        raise ValueError(f"unknown x-omniocr keys {sorted(unknown)}")
    normalizer = raw.get("normalizer", "none")
    if normalizer not in NORMALIZERS:
        raise ValueError(f"normalizer must be one of {sorted(NORMALIZERS)}")
    derivation = raw.get("derivation")
    derived_from = _strs(raw.get("derived_from"), "derived_from", 10)
    if derivation is not None and derivation not in DERIVATIONS:
        raise ValueError(f"derivation must be one of {sorted(DERIVATIONS)}")
    if bool(derivation) != bool(derived_from):
        raise ValueError("derivation and derived_from must be given together")
    if derivation and ftype not in ("number", "integer"):
        raise ValueError("derivations apply to numeric fields only")
    cardinality = raw.get("cardinality", "one")
    if cardinality not in ("one", "many"):
        raise ValueError("cardinality must be 'one' or 'many'")
    for b in ("critical", "evidence_required"):
        if b in raw and not isinstance(raw[b], bool):
            raise ValueError(f"{b} must be a boolean")
    unit = raw.get("unit")
    if unit is not None and not (isinstance(unit, str) and 0 < len(unit) <= 16):
        raise ValueError("unit must be a short string")
    role = raw.get("role")
    if role is not None and not (isinstance(role, str) and role.isidentifier() and len(role) <= 32):
        raise ValueError("role must be a short identifier")
    key = _strs(raw.get("key"), "key", 5)
    if key and ftype != "array":
        raise ValueError("key applies to arrays of objects only")
    regions = _strs(raw.get("regions"), "regions", len(REGIONS))
    if set(regions) - REGIONS:
        raise ValueError(f"regions must be drawn from {sorted(REGIONS)}")
    rel_raw = raw.get("relations") or []
    if not isinstance(rel_raw, list) or len(rel_raw) > 10:
        raise ValueError("relations must be a list of at most 10 objects")
    relations: list[tuple[str, str]] = []
    for r in rel_raw:
        if not (isinstance(r, dict) and set(r) == {"kind", "with"} and r["kind"] in RELATION_KINDS):
            raise ValueError(f"relations entries need kind in {sorted(RELATION_KINDS)} and with")
        if not (isinstance(r["with"], str) and 0 < len(r["with"]) <= 200):
            raise ValueError("relation 'with' must be a field path")
        relations.append((r["kind"], r["with"]))
    return FieldSemantics(
        regions=regions,
        relations=tuple(relations),
        aliases=_strs(raw.get("aliases"), "aliases"),
        critical=bool(raw.get("critical", False)),
        unit=unit,
        cardinality=cardinality,
        evidence_required=bool(raw.get("evidence_required", True)),
        normalizer=normalizer,
        key=key,
        derived_from=derived_from,
        derivation=derivation,
        role=role,
        labels_en=_strs(raw.get("labels_en"), "labels_en"),
        context=_strs(raw.get("context"), "context", 10),
    )
