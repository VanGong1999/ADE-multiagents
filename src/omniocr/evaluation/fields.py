"""Deterministic field scoring (FR-20.1, FR-20.3).

Strict EM compares the trimmed NFC string. The normalized view only folds what the field type allows:
money/number through Decimal (thousand separators and currency marks dropped), dates to ISO. Arrays are
aligned by a declared key or by position, never by best matching, so an ownership error cannot be hidden.
Every ground-truth field stays in the denominator whether or not the system produced it.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

from omniocr.extraction.normalize import currency_conflict, decimal_token, split_currency

EVALUATOR_VERSION = "fields-4"
_NUMERIC = {"money", "number", "decimal"}
_DATE = re.compile(r"^\s*(\d{4})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})\s*日?\s*$")


def _strict(v: Any) -> str | None:
    if v is None:
        return None
    s = unicodedata.normalize("NFC", str(v)).strip()
    return s or None


def normalize(v: Any, kind: str) -> str | None:
    s = _strict(v)
    if s is None:
        return None
    if kind in _NUMERIC:
        digits, markers = split_currency(s)
        d = decimal_token(digits)
        if d is None or currency_conflict(markers, None):
            return s
        if d.is_zero():
            return "0"
        fixed = format(d, "f")
        return fixed.rstrip("0").rstrip(".") if "." in fixed else fixed
    if kind == "date":
        m = _DATE.match(s)
        return f"{int(m[1]):04d}-{int(m[2]):02d}-{int(m[3]):02d}" if m else s
    return s


def _units_agree(expected: Any, predicted: Any, kind: str) -> bool:
    if kind not in _NUMERIC:
        return True
    _, expected_units = split_currency(str(expected))
    _, predicted_units = split_currency(str(predicted))
    return not currency_conflict(expected_units + predicted_units, None)


@dataclass(frozen=True)
class FieldSpec:
    path: str
    kind: str = "string"
    critical: bool = False


@dataclass
class FieldOutcome:
    path: str
    status: str  # correct | wrong | missing | inserted | absent
    strict_match: bool
    critical: bool
    supported: bool | None = None
    role_error_from: str | None = None


@dataclass
class DocScore:
    doc_id: str
    outcomes: list[FieldOutcome] = field(default_factory=list)

    def counts(self, critical_only: bool = False) -> dict[str, int]:
        rows = [o for o in self.outcomes if o.critical or not critical_only]
        c = {k: 0 for k in ("correct", "wrong", "missing", "inserted", "absent")}
        for o in rows:
            c[o.status] += 1
        c["strict_correct"] = sum(1 for o in rows if o.strict_match)
        c["predicted"] = c["correct"] + c["wrong"] + c["inserted"]
        c["truth"] = c["correct"] + c["wrong"] + c["missing"]
        c["unsupported"] = sum(
            1 for o in rows if o.status in ("correct", "wrong", "inserted") and o.supported is False
        )
        c["role_errors"] = sum(1 for o in rows if o.role_error_from is not None)
        return c

    @property
    def document_em(self) -> bool:
        return all(o.status in ("correct", "absent") for o in self.outcomes)


def score_fields(
    doc_id: str,
    truth: dict[str, Any],
    predicted: dict[str, Any],
    specs: list[FieldSpec],
    supported: dict[str, bool] | None = None,
) -> DocScore:
    """``supported`` maps a predicted path to whether it carries verifiable evidence; unknown stays None."""
    out = DocScore(doc_id)
    norm_truth = {s.path: normalize(truth.get(s.path), s.kind) for s in specs}
    for spec in specs:
        t = norm_truth[spec.path]
        p = normalize(predicted.get(spec.path), spec.kind)
        strict = _strict(truth.get(spec.path)) is not None and _strict(truth.get(spec.path)) == _strict(
            predicted.get(spec.path)
        )
        if t is None and p is None:
            status = "absent"
        elif t is None:
            status = "inserted"
        elif p is None:
            status = "missing"
        else:
            agrees = p == t and _units_agree(truth[spec.path], predicted[spec.path], spec.kind)
            status = "correct" if agrees else "wrong"
        role = None
        if status in ("wrong", "inserted") and p is not None:
            role = next(
                (
                    o
                    for o, v in norm_truth.items()
                    if o != spec.path and v == p and _units_agree(truth[o], predicted[spec.path], spec.kind)
                ),
                None,
            )
        out.outcomes.append(
            FieldOutcome(
                spec.path,
                status,
                strict,
                spec.critical,
                None if supported is None or p is None else supported.get(spec.path),
                role,
            )
        )
    return out


def align_items(
    truth: list[dict[str, Any]], predicted: list[dict[str, Any]], key: tuple[str, ...] | None
) -> list[tuple[dict[str, Any] | None, dict[str, Any] | None]]:
    """Pair rows by a declared key (first unused match in order) or by index when no key is declared."""
    if key is None:
        n = max(len(truth), len(predicted))
        return [
            (truth[i] if i < len(truth) else None, predicted[i] if i < len(predicted) else None)
            for i in range(n)
        ]

    def k(row: dict[str, Any]) -> tuple[str | None, ...]:
        return tuple(_strict(row.get(x)) for x in key)

    used: set[int] = set()
    pairs: list[tuple[dict[str, Any] | None, dict[str, Any] | None]] = []
    for t in truth:
        j = next((i for i, p in enumerate(predicted) if i not in used and k(p) == k(t)), None)
        if j is None:
            pairs.append((t, None))
        else:
            used.add(j)
            pairs.append((t, predicted[j]))
    pairs.extend((None, p) for i, p in enumerate(predicted) if i not in used)
    return pairs


@dataclass
class Aggregate:
    docs: list[DocScore] = field(default_factory=list)

    def add(self, d: DocScore) -> None:
        self.docs.append(d)

    def report(self, critical_only: bool = False) -> dict[str, Any]:
        tot: dict[str, int] = {}
        for d in self.docs:
            for k, v in d.counts(critical_only).items():
                tot[k] = tot.get(k, 0) + v
        pred, truth, ok = tot.get("predicted", 0), tot.get("truth", 0), tot.get("correct", 0)
        p = ok / pred if pred else None
        r = ok / truth if truth else None
        documents_evaluated = documents_matched = 0
        for doc in self.docs:
            outcomes = [o for o in doc.outcomes if not critical_only or o.critical]
            if critical_only and not outcomes:
                continue
            documents_evaluated += 1
            documents_matched += all(o.status in ("correct", "absent") for o in outcomes)
        return {
            "documents": len(self.docs),
            "truth_fields": truth,
            "predicted_fields": pred,
            "correct": ok,
            "strict_correct": tot.get("strict_correct", 0),
            "wrong": tot.get("wrong", 0),
            "missing": tot.get("missing", 0),
            "inserted": tot.get("inserted", 0),
            "precision": p,
            "recall": r,
            "f1": (2 * p * r / (p + r)) if p and r else (0.0 if p is not None and r is not None else None),
            "exact_match": ok / truth if truth else None,
            "strict_exact_match": tot.get("strict_correct", 0) / truth if truth else None,
            "unsupported_field_rate": tot.get("unsupported", 0) / pred if pred else None,
            "role_errors": tot.get("role_errors", 0),
            "documents_evaluated": documents_evaluated,
            "documents_matched": documents_matched,
            "document_em": documents_matched / documents_evaluated if documents_evaluated else None,
            "evaluator": EVALUATOR_VERSION,
        }
