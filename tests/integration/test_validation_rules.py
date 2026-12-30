"""FR-07 validation DSL: closed rule kinds, no eval, bounded regexes, values never rewritten, and rule
violations surface as review reasons through the normal job entry point."""

from __future__ import annotations

from decimal import Decimal

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from omniocr.data_factory.synth import generate
from omniocr.intake.service import OptionsRejected
from omniocr.storage.models import ReviewItem
from omniocr.validation.rules import parse_amount, parse_rules, validate

pytestmark = pytest.mark.integration


def _codes(values: dict[str, str | None], raw: list[dict]) -> list[str]:
    return [f"{v.rule_id}:{v.code}" for v in validate(values, parse_rules(raw))]


def test_each_rule_kind_accepts_and_rejects() -> None:
    rules = [
        {"rule_id": "req", "kind": "required", "field": "a"},
        {"rule_id": "re", "kind": "regex", "field": "b", "pattern": r"HT-\d{4}"},
        {"rule_id": "dt", "kind": "date", "field": "c"},
        {"rule_id": "num", "kind": "number", "field": "d", "min": "0", "max": "1000"},
        {"rule_id": "len", "kind": "length", "field": "b", "min": 7, "max": 7},
        {"rule_id": "cs", "kind": "charset", "field": "e", "allowed": "digits"},
        {"rule_id": "luhn", "kind": "check_digit", "field": "f", "algorithm": "luhn"},
        {"rule_id": "id", "kind": "check_digit", "field": "g", "algorithm": "cn_resident_id"},
        {"rule_id": "uscc", "kind": "check_digit", "field": "h", "algorithm": "cn_uscc"},
        {"rule_id": "sum", "kind": "decimal_sum", "parts": ["p1", "p2"], "total": "t"},
        {"rule_id": "en", "kind": "enum", "field": "i", "values": ["CNY", "USD"]},
    ]
    good = {
        "a": "x",
        "b": "HT-2024",
        "c": "2024年03月01日",
        "d": "1,000.00",
        "e": "0123",
        "f": "79927398713",
        "g": "00000020000101003X",
        "h": "91350100M000100Y43",
        "p1": "0.10",
        "p2": "0.20",
        "t": "0.30",
        "i": "CNY",
    }
    assert _codes(good, rules) == []
    bad = {
        "a": " ",
        "b": "HT-20245",
        "c": "2024-02-30",
        "d": "1000.01",
        "e": "O123",
        "f": "79927398710",
        "g": "000000200001010030",
        "h": "91350100M000100Y40",
        "p1": "0.10",
        "p2": "0.20",
        "t": "0.31",
        "i": "cny",
    }
    assert sorted(_codes(bad, rules)) == sorted(
        [
            "req:required_missing",
            "re:pattern_mismatch",
            "dt:invalid_date",
            "num:out_of_range",
            "len:length_out_of_range",
            "cs:charset_violation",
            "luhn:check_digit_failed",
            "id:check_digit_failed",
            "uscc:check_digit_failed",
            "sum:sum_mismatch",
            "en:not_in_enum",
        ]
    )
    assert bad["e"] == "O123"  # never rewritten to 0123


def test_amounts_are_decimal_and_strict() -> None:
    assert parse_amount("0.1") + parse_amount("0.2") == Decimal("0.3")  # type: ignore[operator]
    assert parse_amount("1,234.50") == Decimal("1234.50")
    assert parse_amount("¥250,523.75") == Decimal("250523.75")
    assert parse_amount("-$5") == Decimal("-5")
    for s in ["1,23.4", "¥¥12", "12¥", "12,3456", "1e3", "NaN", "", "RMB12"]:
        assert parse_amount(s) is None, s


def test_missing_values_only_fail_required() -> None:
    rules = [
        {"rule_id": "re", "kind": "regex", "field": "x", "pattern": r"\d+"},
        {"rule_id": "sum", "kind": "decimal_sum", "parts": ["p"], "total": "t"},
    ]
    assert _codes({"x": None, "p": None, "t": "1"}, rules) == []


@pytest.mark.parametrize(
    "raw",
    [
        [{"rule_id": "x", "kind": "python", "code": "__import__('os')"}],
        [{"rule_id": "x", "kind": "regex", "field": "a", "pattern": r"(a+)+$"}],
        [{"rule_id": "x", "kind": "regex", "field": "a", "pattern": r"a*a*a*a*b"}],
        [{"rule_id": "x", "kind": "regex", "field": "a", "pattern": "a" * 201}],
        [{"rule_id": "x", "kind": "regex", "field": "a", "pattern": "[unclosed"}],
        [{"rule_id": "Bad ID", "kind": "required", "field": "a"}],
        [{"rule_id": "x", "kind": "required", "field": "a", "eval": "1"}],
    ],
)
def test_unsafe_or_unknown_rules_are_refused(raw: list[dict]) -> None:
    with pytest.raises((ValidationError, ValueError)):
        parse_rules(raw)


def test_long_inputs_are_capped_before_matching() -> None:
    rules = [{"rule_id": "re", "kind": "regex", "field": "a", "pattern": r"\d*\d*x"}]
    assert _codes({"a": "1" * 300}, rules) == ["re:input_too_long"]
    assert _codes({"a": "1" * 2000}, [{"rule_id": "l", "kind": "length", "field": "a"}]) == [
        "l:input_too_long"
    ]


def test_job_rejects_invalid_rules_at_intake(app) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(OptionsRejected):
        app.submit(generate(3), "k", options={"rules": [{"rule_id": "x", "kind": "shell", "cmd": "id"}]})
    with pytest.raises(OptionsRejected):
        app.submit(generate(3), "k2", options={"mode": "turbo"})


def test_rule_violations_become_review_reasons(app) -> None:  # type: ignore[no-untyped-def]
    from tests.conftest import CONTRACT_FIELDS

    rules = [
        {"rule_id": "contract.format", "kind": "regex", "field": "contract_no", "pattern": r"ZZ-\d+"},
        {"rule_id": "amount.max", "kind": "number", "field": "amount", "max": "0"},
    ]
    app.submit(generate(3), "k", options={"fields": CONTRACT_FIELDS, "rules": rules})
    app.ctx.runner().run_until_idle()
    with app.ctx.db.tenant_session(app.a.scope) as s:
        items = list(s.execute(select(ReviewItem)).scalars())
    reasons = {r for it in items for r in it.reason_codes}
    assert "RULE_VIOLATION:contract.format:pattern_mismatch" in reasons
    assert "RULE_VIOLATION:amount.max:out_of_range" in reasons
