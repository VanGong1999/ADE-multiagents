"""Strict parsing of provider output (FR-17.3, FR-17.8).

Accepted shape::

    {"fields": [{"path": "invoice_no", "value": "123", "atoms": ["p0-l3"], "quote": "123"}, ...]}

Invalid JSON, duplicate keys, non-finite numbers, excessive depth/size and non-object roots reject the
whole reply. Individual proposals are rejected for unknown paths or atom IDs that are not in the context
that was sent. Coordinates, scores, IDs or probabilities supplied by a model are dropped and recorded —
geometry and confidence come only from OCR evidence. Numbers are read as Decimal, never float."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

from omniocr.schema.compiler import MAX_ITEMS, CompiledSchema

MAX_REPLY_BYTES = 512 * 1024
MAX_DEPTH = 8
MAX_PROPOSALS = 2000
MAX_VALUE_CHARS = 2000
MAX_ATOMS = 20
MODEL_SUPPLIED = frozenset(
    {
        "bbox",
        "box",
        "polygon",
        "coordinates",
        "coords",
        "page",
        "score",
        "confidence",
        "probability",
        "p_correct",
        "atom_text",
        "evidence_id",
        "id",
    }
)
_PATH = re.compile(
    r"^[A-Za-z_][A-Za-z0-9_]{0,63}(\[\d{1,5}\])?(\.[A-Za-z_][A-Za-z0-9_]{0,63}(\[\d{1,5}\])?){0,5}$"
)
_INDEX = re.compile(r"\[(\d+)\]")


class ReplyRejected(ValueError):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code


@dataclass(frozen=True)
class Proposal:
    provider: str
    chunk: int
    path: str  # concrete, e.g. "line_items[2].amount"
    schema_path: str  # e.g. "line_items[].amount"
    item_index: int | None
    value: str
    atom_ids: tuple[str, ...]
    quote: str | None = None


@dataclass
class Parsed:
    proposals: list[Proposal] = field(default_factory=list)
    rejected: list[dict[str, str]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _depth(x: Any, d: int = 0) -> int:
    if d > MAX_DEPTH:
        return d
    if isinstance(x, dict):
        return max((_depth(v, d + 1) for v in x.values()), default=d + 1)
    if isinstance(x, list):
        return max((_depth(v, d + 1) for v in x), default=d + 1)
    return d


def loads_strict(raw: bytes | str) -> Any:
    if len(raw) > MAX_REPLY_BYTES:
        raise ReplyRejected("REPLY_TOO_LARGE", str(len(raw)))

    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for k, v in items:
            if k in out:
                raise ReplyRejected("DUPLICATE_KEY", k[:40])
            out[k] = v
        return out

    def const(name: str) -> Any:
        raise ReplyRejected("NON_FINITE_NUMBER", name)

    try:
        doc = json.loads(
            raw, object_pairs_hook=pairs, parse_float=Decimal, parse_int=Decimal, parse_constant=const
        )
    except InvalidOperation as exc:
        raise ReplyRejected("INVALID_NUMBER") from exc
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ReplyRejected("INVALID_JSON", type(exc).__name__) from exc
    except RecursionError as exc:
        raise ReplyRejected("TOO_DEEP") from exc
    if _depth(doc) > MAX_DEPTH:
        raise ReplyRejected("TOO_DEEP")
    return doc


def _value(v: Any) -> str | None:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, Decimal):
        if not v.is_finite():
            raise ReplyRejected("NON_FINITE_NUMBER")
        # Bound the expanded fixed-point representation before allocating it.
        places = v.as_tuple().exponent
        assert isinstance(places, int)
        whole = 1 if v.is_zero() else max(1, v.adjusted() + 1)
        if v.is_signed() + whole + (1 - places if places < 0 else 0) > MAX_VALUE_CHARS:
            raise ValueError("VALUE_TOO_LONG")
        return format(v, "f")
    if isinstance(v, str):
        if len(v) > MAX_VALUE_CHARS:
            raise ValueError("VALUE_TOO_LONG")
        return v
    if v is None:
        return None
    raise ValueError("VALUE_NOT_SCALAR")


def parse_reply(
    raw: bytes | str,
    schema: CompiledSchema,
    known_atoms: Mapping[str, str] | set[str],
    provider: str,
    chunk: int,
) -> Parsed:
    """``known_atoms`` maps each citation the context offered to its atom ID (a plain set means atom IDs
    cite themselves). Proposals carry resolved atom IDs only."""
    cites = known_atoms if isinstance(known_atoms, Mapping) else {a: a for a in known_atoms}
    doc = loads_strict(raw)
    if not isinstance(doc, dict):
        raise ReplyRejected("ROOT_NOT_OBJECT")
    out = Parsed()
    extra = set(doc) - {"fields"}
    if extra:
        out.warnings.append(f"IGNORED_TOP_LEVEL_KEYS:{','.join(sorted(extra))[:80]}")
    items = doc.get("fields", [])
    if not isinstance(items, list):
        raise ReplyRejected("FIELDS_NOT_LIST")
    if len(items) > MAX_PROPOSALS:
        raise ReplyRejected("TOO_MANY_PROPOSALS", str(len(items)))
    leaves = {f.path for f in schema.leaves()}
    for i, it in enumerate(items):
        where = f"fields[{i}]"
        if not isinstance(it, dict):
            out.rejected.append({"where": where, "reason": "PROPOSAL_NOT_OBJECT"})
            continue
        supplied = set(it) & MODEL_SUPPLIED
        if supplied:
            out.warnings.append(f"MODEL_SUPPLIED_IGNORED:{','.join(sorted(supplied))}")
        unknown = set(it) - MODEL_SUPPLIED - {"path", "value", "atoms", "quote"}
        if unknown:
            out.warnings.append(f"UNKNOWN_PROPOSAL_KEYS:{','.join(sorted(unknown))[:80]}")
        path = it.get("path")
        if not isinstance(path, str) or not _PATH.match(path):
            out.rejected.append({"where": where, "reason": "INVALID_PATH"})
            continue
        indices = [int(x) for x in _INDEX.findall(path)]
        if any(x >= MAX_ITEMS for x in indices) or len(indices) > 1:
            out.rejected.append({"where": where, "reason": "INVALID_INDEX"})
            continue
        schema_path = _INDEX.sub("[]", path)
        if schema_path.endswith("[]") and schema_path[:-2] in leaves:
            schema_path = schema_path[:-2]  # an element of a scalar array
        if schema_path not in leaves:
            out.rejected.append({"where": where, "reason": "UNKNOWN_FIELD"})
            continue
        try:
            value = _value(it.get("value"))
        except ValueError as exc:
            out.rejected.append({"where": where, "reason": str(exc), "path": schema_path})
            continue
        if value is None:
            continue  # the provider reports the field as absent
        atoms = it.get("atoms", [])
        if (
            not isinstance(atoms, list)
            or len(atoms) > MAX_ATOMS
            or not all(isinstance(a, str) for a in atoms)
        ):
            out.rejected.append({"where": where, "reason": "INVALID_ATOMS", "path": schema_path})
            continue
        if any(a not in cites for a in atoms):
            out.rejected.append({"where": where, "reason": "UNKNOWN_ATOM", "path": schema_path})
            continue
        atoms = list(dict.fromkeys(cites[a] for a in atoms))
        quote = it.get("quote")
        if quote is not None and (not isinstance(quote, str) or len(quote) > MAX_VALUE_CHARS):
            quote = None
            out.warnings.append("INVALID_QUOTE_IGNORED")
        out.proposals.append(
            Proposal(
                provider,
                chunk,
                path,
                schema_path,
                indices[0] if indices else None,
                value,
                tuple(dict.fromkeys(atoms)),
                quote,
            )
        )
    return out
