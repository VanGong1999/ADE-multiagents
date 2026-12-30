"""Cross-check explicitly paired printed CNY amounts. Never infer an OCR character from the digits."""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Any

from omniocr.domain.evidence import EvidenceRef
from omniocr.domain.ir import Atom, DocumentRevision
from omniocr.extraction.contract_price import (
    AGREEMENT_SCOPE,
    SERVICE_SCOPE,
    VARIANT_WORDS,
    WORDS_ONLY,
    before_tax_clause,
    cost_scope_unclear,
    declared_pair,
    figures_first_pair,
    gross_tax_mismatch,
    included_cost_pair,
    paragraph_total,
    printed_total,
    ruled_gross,
    separate_net_clause,
    service_capitals,
    table_price,
    tax_detail,
    tax_mismatch,
    variant_spelling,
)
from omniocr.extraction.grounding import (
    GroundingContext,
    agreement_neighbor,
    capital_role,
    detached_neighbor,
    fold_brackets,
    lump_spans,
    price_neighbor,
    procurement_words,
    span_evidence,
    stacked_neighbor,
    total_neighbor,
)
from omniocr.extraction.normalize import clipped_amount

MISMATCH = "CNY_WORDS_MISMATCH"
UNREADABLE = "CNY_WORDS_UNREADABLE"
TAX_MISMATCH = "CNY_TAX_MISMATCH"
HOLD_REASONS = frozenset(
    {
        AGREEMENT_SCOPE,
        MISMATCH,
        UNREADABLE,
        SERVICE_SCOPE,
        VARIANT_WORDS,
        TAX_MISMATCH,
        "AMOUNT_FRAGMENTED_DIGITS",
        "AMOUNT_CLAUSE_CONTINUES",
    }
)
_DIGITS = "零壹贰叁肆伍陆柒捌玖"
_SMALL = {"仟": 1000, "佰": 100, "拾": 10}
_LARGE = {"亿": 100000000, "万": 10000}
_FRACTION = re.compile(
    r"(?:(?P<jiao>[壹贰叁肆伍陆柒捌玖])角|零)?(?P<fen>[壹贰叁肆伍陆柒捌玖])分|(?P<only>[壹贰叁肆伍陆柒捌玖])角[整正]?|[整正]"
)


def _spell(n: int) -> str:
    """Canonical positive yuan spelling. Round trip to reject dropped, repeated or reordered units."""
    if n == 0:
        return "零"
    out = ""
    gap = False
    for divisor, suffix in ((100000000, "亿"), (10000, "万"), (1, "")):
        section, n = divmod(n, divisor)
        if not section:
            gap = bool(out)
            continue
        if out and (gap or section < 1000):
            out += "零"
        group = ""
        gap = False
        for multiplier, unit in ((1000, "仟"), (100, "佰"), (10, "拾"), (1, "")):
            digit, section = divmod(section, multiplier)
            if not digit:
                gap = bool(group)
                continue
            group += ("零" if gap else "") + _DIGITS[digit] + unit
            gap = False
        out += group + suffix
        gap = False
    return out


def financial_amount(raw: str) -> str | None:
    if len(raw) > 128:
        return None
    clean = "".join(raw.split()).removeprefix("人民币").replace("圆", "元")
    whole, _, tail = clean.partition("元")
    parts = _FRACTION.fullmatch(tail)
    if not whole or not parts:
        return None
    value = group = digit = 0
    for ch in whole:
        if ch in _DIGITS:
            digit = _DIGITS.index(ch)
        elif ch in _SMALL:
            group += digit * _SMALL[ch]
            digit = 0
        elif ch in _LARGE:
            value += (group + digit) * _LARGE[ch]
            group = digit = 0
        else:
            return None
    value += group + digit
    if value >= 10**12 or _spell(value) != whole:
        return None
    jiao = _DIGITS.index(parts["jiao"] or parts["only"] or "零")
    fen = _DIGITS.index(parts["fen"] or "零")
    return f"{value}.{jiao}{fen}"


# One-to-one bracket folding preserves offsets into the actual OCR line.
_CONTRACT = r"(?:合同含税总金额|合同含税总价|合同价税合计|合同总金额|合同金额|合同总价|合同价款|金额)"
_LABEL = re.compile(rf"^\s*(?P<role>{_CONTRACT}|价税合计|人民币)?\s*[:：]?\s*(?:（大写）|大写)\s*[:：]?\s*")
_LOWER = re.compile(r"（小写）|小写")
_NUMERIC = re.compile(rf"\s*(?P<role>本?{_CONTRACT}|价税合计)\s*(?:（小写）|小写|（含税）)?\s*[:：为]?\s*")
_INLINE = re.compile(
    r"(?P<digits>(?:人民币|[￥¥])?\s*\d[\d.,，． ]{0,28}\s*元整?)\s*"
    r"（\s*(?:人民币)?大写\s*[:：]\s*(?P<words>[^（）\n]{1,128})）[。]?\s*"
)


def inline_pair(text: str) -> tuple[int, int, int, int] | None:
    """Require one bounded, labelled pair and preserve offsets into the unmodified line."""
    if len(text) > 512:
        return None
    folded = fold_brackets(text)
    label = _NUMERIC.match(folded)
    if not label or not (pair := _INLINE.fullmatch(folded, label.end())):
        return None
    return *pair.span("digits"), *pair.span("words")


def _line(ctx: GroundingContext, atom_id: str) -> Atom | None:
    atom = ctx.atoms.get(atom_id)
    if atom and atom.kind == "word" and atom.parent_id:
        atom = ctx.atoms.get(atom.parent_id)
    return atom if atom and atom.is_text_unit and atom.text_span and len(atom.text) <= 512 else None


def _words(line: Atom) -> tuple[str | None, int, int] | None:
    text = fold_brackets(line.text)
    if declared_pair(text):
        return None  # already paired on this line, never borrow for an adjacent price
    label = _LABEL.match(text)
    if not label:
        return None
    stop = _LOWER.search(text, label.end())
    end = stop.start() if stop else len(text)
    return label["role"], label.end(), len(text[:end].rstrip())


def is_words_observation(ctx: GroundingContext, atom_id: str, span: tuple[int, int] | None) -> bool:
    line = _line(ctx, atom_id)
    if not line or not line.text_span or not span:
        return False
    if ctx.labels.purchase_contract and (
        pair := paragraph_total(fold_brackets(line.text)) or declared_pair(fold_brackets(line.text))
    ):
        return span[0] - line.text_span[0] < pair[3] and span[1] - line.text_span[0] > pair[2]
    part = _words(line)
    return bool(part and span[0] - line.text_span[0] < part[2])


def capital_evidence(ctx: GroundingContext, ev: dict[str, Any]) -> tuple[str, str] | None:
    line = _line(ctx, ev["atom_id"])
    if not line or not line.text_span or not ev.get("text_span"):
        return None
    start, end = (pos - line.text_span[0] for pos in ev["text_span"])
    label = capital_role(ctx, line, start, end)
    if not label or not (value := financial_amount(line.text[start:end])):
        return None
    return label, value


def intact_price(ctx: GroundingContext, ev: dict[str, Any]) -> bool:
    """Recheck the complete cited price, including intact inline pairs and forms."""
    line = _line(ctx, ev["atom_id"])
    if not line or not line.text_span or not ev.get("text_span"):
        return True
    start, end = (p - line.text_span[0] for p in ev["text_span"])
    if clipped_amount(line.text, start, end):
        return False
    text = fold_brackets(line.text)
    if ctx.labels.purchase_contract and (fee := agreement_neighbor(ctx, line)):
        return fee[0].digits == (start, end)
    if form := printed_total(text):
        return form.digits == (start, end)
    pair = (
        inline_pair(line.text)
        or paragraph_total(text)
        or figures_first_pair(text)
        or declared_pair(text)
        or table_price(text)
    )
    if not pair and ctx.labels.purchase_contract:
        if detached := detached_neighbor(ctx, line):
            return detached[2].digits == (start, end)
        if stack := stacked_neighbor(ctx, line):
            return stack[2].digits == (start, end)
        if wrapped := price_neighbor(ctx, line) or total_neighbor(ctx, line):
            return wrapped[1][:2] == (start, end)
    return not pair or pair[:2] == (start, end)


def valid_continuation(
    rev: DocumentRevision, digits: EvidenceRef, words: EvidenceRef, tail: EvidenceRef
) -> bool:
    """Reconstruct all three spans independently of the stored price check."""
    atoms = rev.atom_index()

    def owning_line(ref: EvidenceRef) -> Atom | None:
        a = atoms.get(ref.atom_id)
        return atoms.get(a.parent_id) if a and a.kind == "word" and a.parent_id else a

    first, second = owning_line(digits), owning_line(tail)
    if (
        not first
        or not second
        or owning_line(words) is not first
        or not first.text_span
        or not second.text_span
    ):
        return False
    spans = lump_spans(rev, first, second)
    if not spans or not spans[4]:
        return False
    a, b = first.text_span[0], second.text_span[0]
    return (
        digits.text_span == (a + spans[0], a + spans[1])
        and words.text_span == (a + spans[2], a + spans[3])
        and tail.text_span == (b, b + spans[4])
    )


def check_amounts(ctx: GroundingContext, fields: list[dict[str, Any]]) -> None:
    following = ctx.next_line
    for field in fields:
        if (
            field.get("unit") != "CNY"
            or field["type"] != "number"
            or field.get("item") is not None
            or not field["evidence"]
        ):
            continue
        ev = field["evidence"][0]
        line = _line(ctx, ev["atom_id"])
        if not line or not line.text_span or not ev.get("text_span"):
            continue
        start, end = (v - line.text_span[0] for v in ev["text_span"])
        if field["name"] == "amount" and capital_role(ctx, line, start, end):
            flags = {*field["reasons"], WORDS_ONLY}
            if service_capitals(fold_brackets(line.text)):
                flags.add(SERVICE_SCOPE)
            field.update(disposition="needs_review", reasons=sorted(flags))
            continue
        inline = inline_pair(line.text)
        if ctx.labels.purchase_contract and not inline:
            folded = fold_brackets(line.text)
            inline = (
                paragraph_total(folded)
                or figures_first_pair(folded)
                or declared_pair(folded)
                or table_price(folded)
            )
        pairs = [(line, inline[2], inline[3])] if inline and (start, end) == inline[:2] else []
        detached = None
        stack = None
        form = None
        agreement = None
        if ctx.labels.purchase_contract and field["name"] == "amount":
            form = printed_total(fold_brackets(line.text))
            if form and form.digits == (start, end):
                if form.stencil:
                    field["reasons"] = sorted({*field["reasons"], "AMOUNT_FORM_REVIEW"})
                    field["disposition"] = "needs_review"
                if form.continues:
                    field.update(
                        normalized=None,
                        disposition="needs_review",
                        reasons=sorted({*field["reasons"], "AMOUNT_CLAUSE_CONTINUES"}),
                    )
            else:
                form = None
            agreement = agreement_neighbor(ctx, line)
            candidate = stacked_neighbor(ctx, line)
            split_tax = detached_neighbor(ctx, line)
            if agreement and agreement[0].digits == (start, end):
                pairs = [(line, *agreement[0].words)]
            elif split_tax and split_tax[2].digits == (start, end):
                detached = split_tax
                pairs = [(detached[0], *detached[2].words)]
            elif candidate and candidate[2].digits == (start, end):
                stack = candidate
                pairs = [(candidate[1], *candidate[2].words)]
            elif not pairs:
                if (start, end) == (0, len(line.text)) and (words := procurement_words(ctx, line)):
                    pairs.append(words)
                wrapped = price_neighbor(ctx, line) or total_neighbor(ctx, line)
                if wrapped and wrapped[1][:2] == (start, end):
                    prior, parts = wrapped
                    pairs.append((prior, parts[2], parts[3]))
        ending_raw = ""
        nxt = following.get(line.atom_id)
        if not pairs and ctx.labels.purchase_contract and field["name"] == "amount":
            lump = lump_spans(ctx.rev, line, nxt)
            if lump and lump[:2] == (start, end):
                pairs.append((line, lump[2], lump[3]))
                if nxt and lump[4]:
                    ending_raw = nxt.text[: lump[4]]
        # Compare both checks against the same original reading, before either veto clears it.
        digits = field["normalized"]
        if line.text[end:].strip() and not pairs:
            if not ctx.labels.purchase_contract or field["name"] != "amount":
                continue
            fragment = fold_brackets(line.text[start:])
            price = before_tax_clause(fragment)
            if not form and (not price or end - start > len(price)):
                continue
            detail = tax_detail(form.breakdown, form.number) if form and form.breakdown else None
            if (detail and detail["tax_status"] == "mismatch") or (
                not detail and field["normalized"] is not None and tax_mismatch(fragment, field["normalized"])
            ):
                field.update(
                    normalized=None,
                    disposition="needs_review",
                    reasons=sorted({*field["reasons"], TAX_MISMATCH}),
                )
        prefix = fold_brackets(line.text[:start])
        numeric = _NUMERIC.fullmatch(prefix)
        if (numeric or form) and not pairs:
            role = numeric["role"] if numeric else form.role if form else None
            for neighbor in (ctx.previous_line.get(line.atom_id), following.get(line.atom_id)):
                if not neighbor or not neighbor.text_span or len(neighbor.text) > 512:
                    continue
                part = _words(neighbor)
                if (
                    part
                    and part[2] == len(neighbor.text.rstrip())
                    and part[0] in (None, "人民币", role, "金额" if role != "价税合计" else role)
                ):
                    pairs.append((neighbor, *part[1:]))
        elif (
            not pairs
            and (part := _words(line))
            and part[0]
            and re.fullmatch(r"\s*(?:（小写）|小写)\s*[:：]?\s*", prefix[part[2] :])
        ):
            pairs.append((line, *part[1:]))
        if len(pairs) != 1:
            continue
        source, left, right = pairs[0]
        if right <= left:
            continue
        raw = source.text[left:right]
        continuation: dict[str, Any] | None = None
        clause_parts = detached[2] if detached else stack[2] if stack else None
        if agreement and agreement[0].digits == (start, end) and agreement[0].continuation:
            tail_line = agreement[1]
            assert tail_line is not None
            a, b = agreement[0].continuation
            continuation = {
                "raw": tail_line.text[a:b],
                "citation": span_evidence(ctx, tail_line, a, b).model_dump(mode="json"),
            }
        elif clause_parts and clause_parts.continuation:
            a, b = clause_parts.continuation
            continuation = {
                "raw": line.text[a:b],
                "citation": span_evidence(ctx, line, a, b).model_dump(mode="json"),
            }
        ending = None
        if (
            source is not line
            and raw.endswith("元")
            and line.text.startswith("整（")
            and start == 2
            and price_neighbor(ctx, line)
        ):
            ending = span_evidence(ctx, line, 0, 1).model_dump(mode="json")
            # The single printed 整 already has a dedicated citation in version 1.
            if continuation and continuation["citation"] == ending:
                continuation = None
        if ending_raw and nxt:
            ending = span_evidence(ctx, nxt, 0, len(ending_raw)).model_dump(mode="json")
        literal = raw + (
            continuation["raw"] if continuation else ending_raw or (line.text[0] if ending else "")
        )
        variant = variant_spelling(literal) if stack and continuation else None
        if variant:
            field.update(disposition="needs_review", reasons=sorted({*field["reasons"], VARIANT_WORDS}))
        computed = financial_amount(variant or literal)
        status = (
            "unreadable"
            if computed is None or digits is None
            else ("match" if Decimal(digits) == Decimal(computed) else "mismatch")
        )
        field["cny_check"] = {
            "version": 1,
            "status": status,
            "raw": raw,
            "computed": computed,
            "citation": span_evidence(ctx, source, left, right).model_dump(mode="json"),
            **({"ending_raw": ending_raw} if ending_raw else {}),
            **({"ending_citation": ending} if ending else {}),
        }
        if continuation:
            field["cny_check"].update(version=2, continuation=continuation)
            field.update(disposition="needs_review", reasons=sorted({*field["reasons"], "CNY_WORDS_WRAPPED"}))
        elif stack and not ending:
            header = stack[0]
            field["cny_check"]["header"] = {
                "raw": header.text,
                "citation": span_evidence(ctx, header, 0, len(header.text)).model_dump(mode="json"),
            }
        if detached:
            _, marker, pair = detached
            start_tax, end_tax = pair.marker
            field["cny_check"]["tax_marker"] = {
                "raw": marker.text[start_tax:end_tax],
                "citation": span_evidence(ctx, marker, start_tax, end_tax).model_dump(mode="json"),
            }
            field.update(
                disposition="needs_review", reasons=sorted({*field["reasons"], "CNY_TAX_MARKER_SEPARATE"})
            )
        contract_amount = ctx.labels.purchase_contract and field["name"] == "amount"
        text = (
            clause_parts.clause
            if clause_parts
            else line.text
            if source is line
            else source.text + " " + line.text
        )
        if status == "match" and contract_amount:
            if source is not line and source.text.rstrip().endswith(("￥", "¥")):
                field.update(
                    disposition="needs_review", reasons=sorted({*field["reasons"], "CNY_CURRENCY_WRAP"})
                )
            if ruled_gross(fold_brackets(text)):
                field.update(
                    disposition="needs_review", reasons=sorted({*field["reasons"], "AMOUNT_FORM_REVIEW"})
                )
            if included_cost_pair(fold_brackets(text)):
                reasons = {*field["reasons"], "CNY_COST_SCOPE"}
                neighbor = following.get(line.atom_id)
                if cost_scope_unclear(text, neighbor.text if neighbor else None):
                    reasons.add("AMOUNT_CLAUSE_CONTINUES")
                    field["normalized"] = None
                field.update(disposition="needs_review", reasons=sorted(reasons))
            if separate_net_clause(fold_brackets(text)):
                field.update(
                    disposition="needs_review", reasons=sorted({*field["reasons"], "CNY_NET_CONTINUATION"})
                )
        if digits is not None and contract_amount and gross_tax_mismatch(fold_brackets(text), digits):
            field.update(
                normalized=None,
                disposition="needs_review",
                reasons=sorted({*field["reasons"], TAX_MISMATCH}),
            )
        if agreement:
            last = agreement[1] or line
            adjacent = following.get(last.atom_id)
            if (
                agreement[0].hold
                or status != "match"
                or cost_scope_unclear(last.text, adjacent.text if adjacent else None)
            ):
                field.update(
                    normalized=None,
                    disposition="needs_review",
                    reasons=sorted({*field["reasons"], AGREEMENT_SCOPE}),
                )
        if status != "match":
            reason = MISMATCH if status == "mismatch" else UNREADABLE
            field.update(
                normalized=None, disposition="needs_review", reasons=sorted({*field["reasons"], reason})
            )
