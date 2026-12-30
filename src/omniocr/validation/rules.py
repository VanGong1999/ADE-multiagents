"""Allowlisted validation DSL (FR-07).

Rules are data (``{"kind": ..., ...}``) parsed into closed models; there is no eval, no user script and
no network. Values are checked verbatim: a rule can reject ``O`` where ``0`` is expected but never
rewrites it. Amounts use ``Decimal``; regexes are size-bounded and refuse nested quantifiers; inputs
are length-capped."""

from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, field_validator

MAX_INPUT = 1000
MAX_RULES = 200
_NESTED_QUANT = re.compile(r"\)[*+?{]")
_UNBOUNDED = re.compile(r"(?<!\\)(?:[*+]|\{\d*,\})")
MAX_UNBOUNDED = 3
MAX_REGEX_INPUT = 256
_AMOUNT = re.compile(r"^[+-]?[¥￥$€£]?(\d{1,3}(,\d{3})+|\d+)(\.\d+)?$")
_CURRENCY = "¥￥$€£"


class _Rule(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    rule_id: str = Field(pattern=r"^[a-z][a-z0-9_.-]{0,63}$")


class Required(_Rule):
    kind: Literal["required"]
    field: str


class Regex(_Rule):
    kind: Literal["regex"]
    field: str
    pattern: str = Field(max_length=200)

    @field_validator("pattern")
    @classmethod
    def _safe(cls, v: str) -> str:
        if _NESTED_QUANT.search(v):
            raise ValueError("quantified groups are not allowed (backtracking risk)")
        if len(_UNBOUNDED.findall(v)) > MAX_UNBOUNDED:
            raise ValueError(f"at most {MAX_UNBOUNDED} unbounded quantifiers")
        try:
            re.compile(v)
        except re.error as exc:
            raise ValueError(f"invalid pattern: {exc.msg}") from exc
        return v


class DateRule(_Rule):
    kind: Literal["date"]
    field: str
    formats: tuple[str, ...] = ("%Y-%m-%d", "%Y年%m月%d日", "%Y/%m/%d")


class Number(_Rule):
    kind: Literal["number"]
    field: str
    min: Decimal | None = None
    max: Decimal | None = None


class Length(_Rule):
    kind: Literal["length"]
    field: str
    min: int = Field(default=0, ge=0)
    max: int = Field(default=MAX_INPUT, ge=1, le=MAX_INPUT)


class Charset(_Rule):
    kind: Literal["charset"]
    field: str
    allowed: Literal["digits", "upper_alnum", "alnum", "cjk", "amount"]


class CheckDigit(_Rule):
    kind: Literal["check_digit"]
    field: str
    algorithm: Literal["luhn", "cn_resident_id", "cn_uscc"]


class DecimalSum(_Rule):
    kind: Literal["decimal_sum"]
    parts: tuple[str, ...] = Field(min_length=1, max_length=50)
    total: str
    tolerance: Decimal = Decimal("0")


class Enum(_Rule):
    kind: Literal["enum"]
    field: str
    values: tuple[str, ...] = Field(min_length=1, max_length=100)


Rule = Annotated[
    Required | Regex | DateRule | Number | Length | Charset | CheckDigit | DecimalSum | Enum,
    Field(discriminator="kind"),
]
_RULES = TypeAdapter(list[Rule])


class Violation(BaseModel):
    model_config = ConfigDict(frozen=True)
    rule_id: str
    field: str
    code: str


def parse_rules(raw: object) -> list[Rule]:
    rules = _RULES.validate_python(raw)
    if len(rules) > MAX_RULES:
        raise ValueError(f"at most {MAX_RULES} rules")
    return rules


def parse_amount(s: str) -> Decimal | None:
    """Strict amount parse: thousands separators only in groups of three; at most one leading currency
    symbol, which is ignored for comparison (the stored value keeps it)."""
    t = s.strip()
    if not _AMOUNT.fullmatch(t):
        return None
    try:
        return Decimal("".join(ch for ch in t if ch not in _CURRENCY and ch != ","))
    except InvalidOperation:
        return None


_CHARSETS = {
    "digits": re.compile(r"^\d+$"),
    "upper_alnum": re.compile(r"^[0-9A-Z]+$"),
    "alnum": re.compile(r"^[0-9A-Za-z]+$"),
    "cjk": re.compile(r"^[\u3400-\u9fff\uf900-\ufaff]+$"),
}


def _luhn(s: str) -> bool:
    if not s.isdigit() or len(s) < 2:
        return False
    total = 0
    for i, ch in enumerate(reversed(s)):
        d = int(ch)
        if i % 2 == 1:
            d = d * 2 - 9 if d * 2 > 9 else d * 2
        total += d
    return total % 10 == 0


def _cn_resident_id(s: str) -> bool:
    if not re.fullmatch(r"\d{17}[\dX]", s):
        return False
    w = [7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2]
    check = "10X98765432"[sum(int(a) * b for a, b in zip(s[:17], w, strict=True)) % 11]
    return s[17] == check


_USCC = "0123456789ABCDEFGHJKLMNPQRTUWXY"


def _cn_uscc(s: str) -> bool:
    if len(s) != 18 or any(c not in _USCC for c in s):
        return False
    w = [1, 3, 9, 27, 19, 26, 16, 17, 20, 29, 25, 13, 8, 24, 10, 30, 28]
    c = 31 - sum(_USCC.index(a) * b for a, b in zip(s[:17], w, strict=True)) % 31
    return s[17] == _USCC[0 if c == 31 else c]


_CHECKS = {"luhn": _luhn, "cn_resident_id": _cn_resident_id, "cn_uscc": _cn_uscc}


def validate(values: dict[str, str | None], rules: list[Rule]) -> list[Violation]:
    """Report violations; ``values`` are never modified. Missing values only fail ``required``."""
    out: list[Violation] = []

    def v(rule: _Rule, field: str, code: str) -> None:
        out.append(Violation(rule_id=rule.rule_id, field=field, code=code))

    for r in rules:
        if isinstance(r, DecimalSum):
            parts = [values.get(p) for p in r.parts]
            total = values.get(r.total)
            if total is None or any(p is None for p in parts):
                continue
            nums = [parse_amount(p) for p in parts if p is not None]
            t = parse_amount(total)
            if t is None or any(n is None for n in nums):
                v(r, r.total, "amount_unparseable")
            elif abs(sum(n for n in nums if n is not None) - t) > r.tolerance:
                v(r, r.total, "sum_mismatch")
            continue
        value = values.get(r.field)
        if isinstance(r, Required):
            if value is None or not value.strip():
                v(r, r.field, "required_missing")
            continue
        if value is None:
            continue
        if len(value) > MAX_INPUT:
            v(r, r.field, "input_too_long")
            continue
        if isinstance(r, Regex):
            if len(value) > MAX_REGEX_INPUT:
                v(r, r.field, "input_too_long")
            elif not re.fullmatch(r.pattern, value):
                v(r, r.field, "pattern_mismatch")
        elif isinstance(r, DateRule):
            if not any(_parses(value, f) for f in r.formats):
                v(r, r.field, "invalid_date")
        elif isinstance(r, Number):
            n = parse_amount(value)
            if n is None:
                v(r, r.field, "not_a_number")
            elif (r.min is not None and n < r.min) or (r.max is not None and n > r.max):
                v(r, r.field, "out_of_range")
        elif isinstance(r, Length):
            if not r.min <= len(value) <= r.max:
                v(r, r.field, "length_out_of_range")
        elif isinstance(r, Charset):
            ok = (
                parse_amount(value) is not None
                if r.allowed == "amount"
                else bool(_CHARSETS[r.allowed].match(value))
            )
            if not ok:
                v(r, r.field, "charset_violation")
        elif isinstance(r, CheckDigit):
            if not _CHECKS[r.algorithm](value):
                v(r, r.field, "check_digit_failed")
        elif isinstance(r, Enum) and value not in r.values:
            v(r, r.field, "not_in_enum")
    return out


def _parses(value: str, fmt: str) -> bool:
    try:
        datetime.strptime(value.strip(), fmt)
    except ValueError:
        return False
    return True
