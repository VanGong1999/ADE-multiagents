"""Deterministic, versioned normalizers (FR-17.3). Same input and normalizer ID give the same output.

Amounts are Decimal (never float); a date without a day stays at month precision and is never padded;
the raw text is always kept next to the normalized value."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, localcontext

from omniocr.extraction.money_context import clipped_cny_context
from omniocr.schema.compiler import CompiledField
from omniocr.schema.templates import CONTRACT_ID_PATTERN, VARIANT_CONTRACT_ID, YEAR_CONTRACT_ID

NORMALIZER_VERSION = "12"
QUANTITY_QUALIFIERS = frozenset("<>≤≥≈≠~±∓约第")

_MIXED_SIGNING = re.compile(r"([0-9]{4})[ \t]*([-/.])[ \t]*([0-9]{1,2})[ \t]*(?!\2)[-/.][ \t]*([0-9]{1,2})")
_DATE = re.compile(r"(\d{4})[ \t]*([-/.])[ \t]*(\d{1,2})(?:[ \t]*\2[ \t]*(\d{1,2}))?")
# Keep offsets on the original text. Only an explicit 年 marker permits spaces
# between year digits. Do not concatenate numeric day or month columns.
_YEAR = r"(?:\d(?:[ \t　]*\d){3}|[〇零一二三四五六七八九](?:[ \t　]*[〇零一二三四五六七八九]){3})"
_PART = (
    r"(?:\d{1,2}|[〇零][ \t　]*[一二三四五六七八九]|"
    r"[一二三四五六七八九十](?:[ \t　]*[一二三四五六七八九十]){0,2})"
)
_HAN_DATE = re.compile(
    rf"({_YEAR})[ \t　]*年[ \t　]*({_PART})[ \t　]*月(?:[ \t　]*({_PART})(?:[ \t　]*日)?)?"
)
# Printed form rules may flank whole fields. Never remove a mark inside a number
# or interpret a missing day as a complete date.
_STENCIL_DATE = re.compile(
    r"[ _\t]{0,16}([0-9]{4})[ _\t]{0,16}年[ _\t]{0,16}([0-9]{1,2})"
    r"[ _\t]{0,16}月[ _\t]{0,16}([0-9]{1,2})[ _\t]{0,16}日[ _\t]{0,16}"
)
_NUM = re.compile(r"^[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?$")
_CURRENCY_CODES = {
    "¥": {"CNY", "JPY"},
    "元": {"CNY"},
    "人民币": {"CNY"},
    "RMB": {"CNY"},
    "$": {"USD", "CAD", "AUD", "NZD", "HKD", "SGD"},
    "€": {"EUR"},
    "£": {"GBP"},
}
_ISO = {code for codes in _CURRENCY_CODES.values() for code in codes}
_MARKER = r"(?:[¥$€£]|人民币|元|" + "|".join(sorted(_ISO | {"RMB"})) + ")"
_PREFIX = re.compile(r"^(" + _MARKER + r")\s*", re.IGNORECASE)
_SUFFIX = re.compile(r"\s*(" + _MARKER + r")$", re.IGNORECASE)
_GLYPH_NUM = re.compile(r"^([^\d\s+\-.,])\s*([+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)$")
NUMBER_TOKEN = re.compile(
    rf"(?:[+−-]?{_MARKER}\s*)?[+−-]?(?:\d{{1,3}}(?:,\d{{3}})+|\d+)(?:\.\d+)?(?:\s*{_MARKER})?", re.IGNORECASE
)
DATE_TOKEN = re.compile(
    rf"(?:{_HAN_DATE.pattern}|\d{{4}}[ \t]*[－．／\-/.][ \t]*\d{{1,2}}(?:[ \t]*[－．／\-/.][ \t]*\d{{1,2}})?)"
)


@dataclass(frozen=True)
class Norm:
    value: str | None
    reasons: tuple[str, ...] = ()
    precision: str | None = None  # "day" | "month" for dates

    @property
    def ok(self) -> bool:
        return self.value is not None


def nfkc(text: str) -> str:
    return unicodedata.normalize("NFKC", text)


_HAN_DIGITS = str.maketrans("〇零一二三四五六七八九", "00123456789")


def _calendar_part(word: str) -> int:
    # Reject ambiguous sequences such as 一二 or 十十. The calendar checks the range.
    if word.isdecimal():
        return int(word)
    token = "".join(word.split()).translate(_HAN_DIGITS)
    if not re.fullmatch(r"0?[1-9]|[23]?十[1-9]?", token):
        return 0
    tens, sep, units = token.partition("十")
    return int(tens or 1) * 10 + int(units or 0) if sep else int(tens)


def _date(text: str) -> Norm:
    literal = nfkc(text).strip()
    if han := _HAN_DATE.fullmatch(literal):
        if han[3] and not han[3].isdecimal() and not literal.endswith("日"):
            return Norm(None, ("DATE_UNPARSEABLE",))
        y = int("".join(han[1].split()).translate(_HAN_DIGITS))
        mo = _calendar_part(han[2])
        day = _calendar_part(han[3]) if han[3] else None
    elif numeric := _DATE.fullmatch(literal):
        y, mo = int(numeric[1]), int(numeric[3])
        day = int(numeric[4]) if numeric[4] else None
    else:
        return Norm(None, ("DATE_UNPARSEABLE",))
    if day is None:
        if not y or not 1 <= mo <= 12:
            return Norm(None, ("DATE_INVALID",))
        return Norm(f"{y:04d}-{mo:02d}", ("DATE_PRECISION_MONTH",), "month")
    try:
        return Norm(date(y, mo, day).isoformat(), (), "day")
    except ValueError:
        return Norm(None, ("DATE_INVALID",))


def currency_conflict(markers: list[str], unit: str | None) -> bool:
    if not markers:
        return False
    codes = _ISO.copy()
    for marker in markers:
        marker = marker.upper()
        codes &= _CURRENCY_CODES.get(marker, {marker})
    if unit:
        unit = nfkc(unit).upper()
        codes &= _CURRENCY_CODES.get(unit, {unit})
    return not codes


def clipped_amount(text: str, start: int, end: int) -> bool:
    """Keep a separated run of digits out of proposals and human citation spans."""
    if not 0 <= start < end <= len(text):
        return True
    before = text[:start].rstrip()
    after = text[end:].lstrip()
    return bool(
        text[start].isdigit()
        and re.search(r"\d[,，.．]?$", before)
        or text[end - 1].isdigit()
        and re.match(r"^[,，.．]?\d", after)
    )


def clipped_number_gap(text: str, start: int, end: int) -> bool:
    """A fragment of a spaced digit run is not evidence of a separate value."""
    for offset in (start, end):
        left = nfkc(text[max(0, offset - 64) : offset])
        right = nfkc(text[offset : offset + 64])
        if not left or not right:
            continue
        a, b = left.rstrip(), right.lstrip()
        if not a or not b:
            continue
        if a[-1].isdecimal() and b[0].isdecimal() and (a != left or b != right):
            # Two explicit decimals can belong to separate columns on one line.
            if re.search(r"\.\d+$", a) and re.match(r"\d+\.\d", b):
                continue
            return True
        if b[0].isdecimal() and re.search(r"\d\s*[,.]$", a):
            return True
        if a[-1].isdecimal() and re.match(r"[,.]\s*\d", b):
            return True
    return False


def clipped_numeric_modifier(text: str, start: int) -> bool:
    # A model may quote just the digits after a sign, comparison or currency mark.
    before = nfkc(text[max(0, start - 64) : start]).rstrip()
    marker = _SUFFIX.search(before)
    if marker:
        before = before[: marker.start()].rstrip()
    if not before:
        return start >= 64
    return before[-1] in QUANTITY_QUALIFIERS or before[-1] in ".−-+"


def clipped_currency_conflict(text: str, start: int, end: int, unit: str | None) -> bool:
    if unit == "CNY" and clipped_cny_context(text, start, end):
        return True
    before = nfkc(text[max(0, start - 32) : start]).rstrip()
    after = nfkc(text[end : end + 32]).lstrip()
    for mark in (before[-1:], after[:1]):
        if mark and unicodedata.category(mark) == "Sc" and mark not in _CURRENCY_CODES:
            return True
    left = _SUFFIX.search(before)
    right = _PREFIX.match(after)
    markers = [m[1] for m in (left, right) if m]
    if not markers:
        return False
    inside = nfkc(text[start:end]).strip()
    markers.extend(m[1] for m in (_PREFIX.match(inside), _SUFFIX.search(inside)) if m)
    return currency_conflict(markers, unit)


def split_currency(text: str) -> tuple[str, list[str]]:
    t = nfkc(text).strip().replace("−", "-")
    # Both -¥10 and ¥-10 carry the same explicit sign and currency.
    sign = ""
    if t[:1] in ("-", "+") and _PREFIX.match(t[1:]):
        sign, t = t[0], t[1:]
    prefix, suffix = _PREFIX.match(t), _SUFFIX.search(t)
    return (
        sign + t[prefix.end() if prefix else 0 : suffix.start() if suffix else len(t)],
        [m[1] for m in (prefix, suffix) if m],
    )


def decimal_token(text: str) -> Decimal | None:
    if not _NUM.fullmatch(text):
        return None
    return Decimal(text.replace(",", ""))


def _number(text: str, integer: bool, unit: str | None) -> Norm:
    t = nfkc(text).strip().replace("−", "-")
    if any(ch in QUANTITY_QUALIFIERS for ch in t):
        return Norm(None, ("QUALIFIED_NUMBER",))
    if any(unicodedata.category(ch) == "Sc" and ch not in _CURRENCY_CODES for ch in t):
        return Norm(None, ("CURRENCY_MARK_UNSUPPORTED",))
    if unit == "CNY" and t.endswith("元整"):
        t = t[:-1]
    digits, markers = split_currency(t)
    if currency_conflict(markers, unit):
        return Norm(None, ("CURRENCY_UNIT_MISMATCH",))
    # Joining adjacent columns or folding a footnote into the amount creates
    # a different number. Keep the transcript for review, including its spacing.
    if re.search(r"\d\s+\d", digits) or any(
        not ch.isdecimal() and any(c.isdecimal() for c in nfkc(ch)) for ch in text if not ch.isascii()
    ):
        return Norm(None, ("AMBIGUOUS_NUMBER",))
    t = digits.replace(" ", "")
    reasons: tuple[str, ...] = ()
    d = decimal_token(t)
    if d is None:
        # one unreadable glyph before a well-formed amount is typically a misread currency sign; the
        # amount is kept but the field can never be accepted without review
        g = _GLYPH_NUM.match(t)
        if g is None:
            return Norm(None, ("NUMBER_UNPARSEABLE",))
        d, reasons = Decimal(g[2].replace(",", "")), ("LEADING_GLYPH_DROPPED",)
    if integer and d != d.to_integral_value():
        return Norm(None, ("INTEGER_EXPECTED",))
    return Norm(format(d, "f"), reasons)


def _string(text: str, normalizer: str) -> Norm:
    if normalizer == "trim":
        return Norm(" ".join(text.split()))
    if normalizer == "upper":
        return Norm(nfkc(text).strip().upper())
    if normalizer == "contract_code_v1":
        # Preserve literal Han characters and case. Never fold circled digits or remove gaps.
        token = text.strip()
        if (
            2 <= len(token) <= 64
            and re.fullmatch(r"[一-鿿]{0,6}[A-Za-z0-9]+(?:[-_/][A-Za-z0-9]+)*", token)
            and re.search("[0-9]", token)
        ):
            return Norm(token)
        return Norm(None, ("IDENTIFIER_FORMAT",))
    if normalizer == "identifier":
        t = nfkc(text).strip()
        return (
            Norm(t)
            if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9\-_/.]{0,127}", t)
            else Norm(None, ("IDENTIFIER_FORMAT",))
        )
    if normalizer == "digits":
        t = nfkc(text).replace(" ", "").strip()
        return Norm(t) if t.isdigit() else Norm(None, ("DIGITS_EXPECTED",))
    return Norm(text.strip())


def _boolean(text: str) -> Norm:
    t = nfkc(text).strip().lower()
    if t in ("true", "yes", "是", "☑", "✓", "checked"):
        return Norm("true")
    if t in ("false", "no", "否", "☐", "unchecked"):
        return Norm("false")
    return Norm(None, ("BOOLEAN_UNPARSEABLE",))


def normalize(text: str, f: CompiledField) -> Norm:
    if (
        f.path == "contract_no"
        and f.semantics.normalizer == "identifier"
        and f.constraints.get("pattern") == CONTRACT_ID_PATTERN
        and (re.fullmatch(YEAR_CONTRACT_ID, text.strip()) or re.fullmatch(VARIANT_CONTRACT_ID, text.strip()))
    ):
        n = Norm(text.strip())
    elif f.type == "date":
        literal = nfkc(text).strip()
        if f.path == "sign_date" and "_" in literal and (parts := _STENCIL_DATE.fullmatch(literal)):
            # A one-digit component adjacent to an underscore may be a dropped digit.
            if any(len(parts[i]) != 2 for i in (2, 3)):
                return Norm(None, ("DATE_UNPARSEABLE",))
            n = _date(f"{parts[1]}-{parts[2]}-{parts[3]}")
            if n.ok:
                n = Norm(n.value, ("DATE_STENCIL_REVIEW",), n.precision)
        elif f.path == "sign_date" and "." in literal and (mixed := _MIXED_SIGNING.fullmatch(literal)):
            n = _date(f"{mixed[1]}-{mixed[3]}-{mixed[4]}")
            if n.ok:
                n = Norm(n.value, ("DATE_MIXED_SEPARATORS",), n.precision)
        elif f.path == "sign_date" and re.fullmatch(r"[0-9]{4}、[0-9]{1,2}\.[0-9]{1,2}", literal):
            n = _date(literal.replace("、", "."))
            if n.ok:
                n = Norm(n.value, ("DATE_SEPARATOR_VARIANT",), n.precision)
        else:
            n = _date(text)
    elif f.type in ("number", "integer"):
        # Spaces between columns are not thousands separators.
        if f.path == "amount" and f.semantics.unit == "CNY" and re.search(r"\d\s+\d", nfkc(text)):
            return Norm(None, ("AMOUNT_FRAGMENTED_DIGITS", "AMBIGUOUS_NUMBER", "NUMBER_UNPARSEABLE"))
        n = _number(text, f.type == "integer", f.semantics.unit)
    elif f.type == "boolean":
        n = _boolean(text)
    else:
        n = _string(text, f.semantics.normalizer)
    if n.value is None:
        return n
    return Norm(n.value, n.reasons + check_constraints(n.value, f), n.precision)


def check_constraints(value: str, f: CompiledField) -> tuple[str, ...]:
    c = f.constraints
    out: list[str] = []
    if f.type in ("string", "date"):
        if len(value) > int(c.get("maxLength", 1 << 30)) or len(value) < int(c.get("minLength", 0)):
            out.append("CONSTRAINT_LENGTH")
        if "pattern" in c and f.type == "string" and re.search(c["pattern"], value) is None:
            out.append("CONSTRAINT_PATTERN")
    if f.type in ("number", "integer"):
        d = Decimal(value)
        if "minimum" in c and d < Decimal(c["minimum"]) or "maximum" in c and d > Decimal(c["maximum"]):
            out.append("CONSTRAINT_RANGE")
        if "exclusiveMinimum" in c and d <= Decimal(c["exclusiveMinimum"]):
            out.append("CONSTRAINT_RANGE")
        if "exclusiveMaximum" in c and d >= Decimal(c["exclusiveMaximum"]):
            out.append("CONSTRAINT_RANGE")
        if "multipleOf" in c:
            step = Decimal(c["multipleOf"])
            # Decimal remainder needs room for the integer part of the quotient.
            with localcontext() as ctx:
                ctx.prec = max(ctx.prec, d.adjusted() - step.adjusted() + 2)
                if not step.is_finite() or step <= 0 or d % step != 0:
                    out.append("CONSTRAINT_MULTIPLE")
    if "enum" in c and value not in {str(x) for x in c["enum"]}:
        out.append("CONSTRAINT_ENUM")
    return tuple(dict.fromkeys(out))


def same_value(a: Norm, b: Norm, f: CompiledField) -> bool:
    if a.value is None or b.value is None:
        return False
    if f.type in ("number", "integer"):
        return Decimal(a.value) == Decimal(b.value)
    return a.value == b.value
