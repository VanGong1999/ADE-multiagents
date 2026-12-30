"""Scoring invariants. No document or OCR service is needed for these checks."""

import pytest
from tools.internal_eval import annotated_counts


def test_missing_job_and_explicit_absence_are_distinct():
    counts = annotated_counts({"amount": "20", "sign_date": None}, None)
    assert counts["truth"] == counts["missing"] == counts["absent"] == 1
    assert counts["predicted"] == counts["located_uncontested_correct"] == 0


@pytest.mark.parametrize(
    ("span", "conflict", "expected"), [([0, 2], False, 1), ([1, 2], False, 0), ([0, 2], True, 0)]
)
def test_normalized_em_is_distinct_from_uncontested_located_em(span, conflict, expected):
    data = {
        "document": {"text": "20"},
        "fields": [
            {
                "name": "amount",
                "normalized": "20.00",
                "raw": "20",
                "evidence": [{"polygon": [[0, 0], [1, 0], [1, 1], [0, 1]], "text_span": span}],
                "reasons": ["FIELD_CONFLICT"] if conflict else [],
            },
            {"name": "contract_no", "normalized": "50"},
        ],
    }
    counts = annotated_counts({"amount": "20"}, data)
    assert counts["predicted"] == counts["correct"] == 1
    assert counts["strict_correct"] == 0
    assert counts["conflicting"] == int(conflict)
    assert counts["located_uncontested_correct"] == expected


@pytest.mark.parametrize("labels", [{}, {"amount": 45}, {"amount": " "}, {"wrong": "123"}])
def test_annotation_names_and_values_must_be_explicit(labels):
    with pytest.raises(ValueError):
        annotated_counts(labels, None)


def test_parse_failures_and_alternative_coverage_use_fields_as_denominator():
    from tools.internal_eval import reading_diagnostics

    alt = {"value": "2024-02-29", "citation": {"atom_id": "local-only"}}
    data = {
        "raw": "local-only",
        "evidence": [{"atom_id": "local-only"}],
        "alternatives": [alt, alt],
        "reasons": ["FIELD_CONFLICT"],
    }
    counts = reading_diagnostics(data)
    assert counts["unparsed_with_evidence"] == counts["conflicts"] == counts["alternative_with_value"] == 1
    assert not counts["unlocated_without_value"] and "local-only" not in str(counts)
    assert reading_diagnostics({})["unlocated_without_value"] == 1
    data.update(normalized="2024-02", provenance={"precision": "month"})
    counts = reading_diagnostics(data)
    assert counts["month_precision"] == counts["normalized"] == 1
    assert not counts["alternative_with_value"] and not counts["unparsed_with_evidence"]
