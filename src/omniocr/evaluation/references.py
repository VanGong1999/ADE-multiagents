"""Blind contract references for development diagnostics. No effect on review or release policy."""

from __future__ import annotations

import re
from datetime import date
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from omniocr.evaluation.fields import EVALUATOR_VERSION, FieldSpec, score_fields

TYPES = {
    "contract_no": "string",
    "party_a": "string",
    "party_b": "string",
    "amount": "money",
    "sign_date": "date",
    "signer": "string",
}
FIELD_NAMES = frozenset(TYPES)
Answers = dict[str, dict[str, Any]]


class Answer(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    state: Literal["value", "absent", "unclear"]
    value: str | None = Field(default=None, min_length=1, max_length=300)
    page: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def validate_answer(self) -> Self:
        if self.state == "value":
            if (
                not self.value
                or not self.page
                or not self.value.isprintable()
                or self.value.strip() != self.value
            ):
                raise ValueError("a transcription requires a page")
        elif self.page is not None or self.value is not None:
            raise ValueError("a non-value must have no transcription")
        return self


class Submission(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal["label", "resolve"]
    revision_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    inspected: list[int] = Field(min_length=1)
    answers: dict[str, Answer] = Field(min_length=1, max_length=6)

    @model_validator(mode="after")
    def validate_fields(self) -> Self:
        if not self.answers.keys() <= FIELD_NAMES or (
            self.action == "label" and self.answers.keys() != FIELD_NAMES
        ):
            raise ValueError("invalid field set")
        for name, answer in self.answers.items():
            if answer.state != "value":
                continue
            value = answer.value or ""
            if name == "amount" and not re.fullmatch(r"(0|[1-9][0-9]{0,15})(\.[0-9]{1,2})?", value):
                raise ValueError("expected amount in yuan")
            if name == "sign_date" and date.fromisoformat(value).isoformat() != value:
                raise ValueError("expected a complete ISO calendar date")
        return self


def disputed(first: Answers, second: Answers) -> set[str]:
    return {k for k in TYPES if first[k] != second[k]}


def reference_values(answers: Answers) -> dict[str, str | None]:
    return {name: item.get("value") for name, item in answers.items() if item["state"] != "unclear"}


def evaluate(answers: Answers, bundle: dict[str, Any]) -> dict[str, Any]:
    """Score only the pinned automatic output. Missing fields, wrong pages and extractions stay visible."""
    labels = reference_values(answers)
    fields = {f["name"]: f for f in bundle["fields"] if f.get("name") in TYPES}
    predictions = {name: f.get("normalized") for name, f in fields.items()}
    text = bundle.get("document", {}).get("text", "")
    supported = {
        name: bool(field.get("raw"))
        and any(
            e.get("polygon") and e.get("text_span") and text[slice(*e["text_span"])] == field["raw"]
            for e in field.get("evidence", [])
        )
        for name, field in fields.items()
    }
    result = score_fields(
        "reference", labels, predictions, [FieldSpec(k, TYPES[k]) for k in labels], supported
    )
    outcomes = {}
    for item in result.outcomes:
        field = fields.get(item.path, {})
        pages = {e.get("page_index") for e in field.get("evidence", []) if e.get("polygon")}
        outcomes[item.path] = {
            "status": item.status,
            "strict": item.strict_match,
            "page_match": answers[item.path]["page"] - 1 in pages if item.status == "correct" else None,
            "conflict": "FIELD_CONFLICT" in field.get("reasons", []),
        }
    return {
        "evaluator": EVALUATOR_VERSION,
        "fields": outcomes,
        "counts": result.counts(),
        "unscored": len(TYPES) - len(labels),
        "document_match": result.document_em if len(labels) == len(TYPES) else None,
    }
