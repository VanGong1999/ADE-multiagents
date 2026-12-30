"""Evidence grounding for proposed values (FR-17.4).

A proposal is supported only when its value (or its deterministic normalization) occurs in a cited atom
of this revision. Occurrence is not ownership: the nearest field label before the value — on the same
line, the preceding line for stacked key/value layouts, or the column header for table cells — must
belong to the target field. A value introduced by another field's label (税额 vs 税率, 发件 vs 收件) is a
role mismatch and never supports the target field. Shared labels (名称 under 购买方 and 销售方) are scoped
by the nearest preceding cue: on the line, then a vertical section label (全电发票 购买方信息 column) to the
left whose height spans the line, then earlier lines of the block."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from functools import cached_property
from typing import Literal

from omniocr.domain.evidence import EvidenceRef
from omniocr.domain.ir import Atom, DocumentRevision
from omniocr.domain.scan_recovery import LEGACY as LEGACY_RECOVERY
from omniocr.extraction.context import form_headers, overlapping_title, side_headers
from omniocr.extraction.contract_date import other_date_label, signing_tail
from omniocr.extraction.contract_names import NAME_PATHS, ContractNames
from omniocr.extraction.contract_price import (
    AGREEMENT_FEE,
    CLAUSE_ROLES,
    PRICE_CELL,
    WORDS_ONLY,
    AgreementFee,
    DetachedTax,
    StackedPrice,
    agreement_fee,
    before_tax_clause,
    changed_price_label,
    clipped_factor,
    declared_pair,
    detached_tax,
    figures_first_pair,
    historical_price,
    lump_sum,
    paragraph_total,
    price_limit,
    printed_total,
    qualified_price,
    qualified_total_prefix,
    stacked_price,
    standalone_capitals,
    table_price,
    total_continuation,
    wrapped_price,
)
from omniocr.extraction.contract_reference import referenced_contract
from omniocr.extraction.identity import (
    clipped_number,
    follows_number,
    historical_number,
    identity_labels,
    party_number,
)
from omniocr.extraction.invoice_reference import IDENTITY, REFERENCE, invoice_reference
from omniocr.extraction.normalize import (
    DATE_TOKEN,
    NUMBER_TOKEN,
    Norm,
    clipped_amount,
    clipped_currency_conflict,
    clipped_number_gap,
    clipped_numeric_modifier,
    nfkc,
    normalize,
    same_value,
)
from omniocr.extraction.parse import Proposal
from omniocr.extraction.signing import (
    adjacent_signing,
    after_format,
    before_signature,
    clipped_signing,
    compact_signing_day,
    next_signing,
    party_date,
    qualified_signing,
    strip_date_party,
)
from omniocr.schema.compiler import CompiledField, CompiledSchema

Kind = Literal["literal", "normalized"]
Box = tuple[float, float, float, float]
MAX_CITED = 5
VERTICAL_ASPECT = 1.5  # a line at least this many times taller than wide, with 2+ glyphs, reads top-down


def _box(a: Atom) -> Box | None:
    if not a.polygon:
        return None
    xs, ys = [p[0] for p in a.polygon], [p[1] for p in a.polygon]
    return min(xs), min(ys), max(xs), max(ys)


def _vertical(b: Box, text: str) -> bool:
    w, h = b[2] - b[0], b[3] - b[1]
    return len("".join(text.split())) >= 2 and w > 0 and h >= VERTICAL_ASPECT * w


@dataclass
class Grounded:
    evidence: list[EvidenceRef] = field(default_factory=list)
    raw: str | None = None
    kind: Kind | None = None
    reasons: list[str] = field(default_factory=list)
    label: str | None = None

    @property
    def supported(self) -> bool:
        return bool(self.evidence)


_BRACKETS = str.maketrans("(〈《<〔【)〉》>〕】", "（（（（（（））））））")


def fold_brackets(text: str) -> str:
    """OCR confuses the bracket forms around labels such as 价税合计（小写）; folding is one character for
    one character, so offsets into the folded text are offsets into the original."""
    return text.translate(_BRACKETS)


def header_label(text: str, invoice: bool) -> str:
    """Compare a complete invoice header only. Never use this key for text spans."""
    if invoice and text.strip() in {
        "货物或应税劳务服务名称",
        "货物或应税劳务，服务名称",
        "货物或应税劳务,服务名称",
    }:
        return "货物或应税劳务、服务名称"
    return text


class Labels:
    """Field labels across the schema, longest first, with the leaf paths that own each label. Label
    and text are compared bracket-folded."""

    def __init__(self, schema: CompiledSchema) -> None:
        owners: dict[str, set[str]] = {}
        for f in schema.leaves():
            for lab in f.semantics.labels:
                owners.setdefault(fold_brackets(lab), set()).add(f.path)
        self.invoice = schema.source.get("$id") == "urn:omniocr:template:vat_invoice"
        self.receipt = schema.source.get("$id") == "urn:omniocr:template:purchase_receipt"
        self.purchase_contract = schema.source.get("$id") == "urn:omniocr:template:purchase_contract"
        self.names = ContractNames(owners) if self.purchase_contract else None
        self.owners = owners
        self.ordered = sorted(owners, key=len, reverse=True)
        # object aliases (e.g. 收件人地址) scope the shared labels of their subfields; a leaf's
        # ``context`` cues (e.g. 购买方) scope its own shared labels
        scopes: dict[str, set[str]] = {}
        for f in schema.fields:
            cues = f.semantics.labels if f.type == "object" else f.semantics.context
            for cue in cues:
                scopes.setdefault(fold_brackets(cue), set()).add(f.path)
        self.scopes = scopes
        self.contextual = {f.path for f in schema.leaves() if f.semantics.context}

    def form_path(self, label: str) -> str | None:
        """Exact contract summary labels only. A generic amount or date has no clear role."""
        if self.names is None:
            return None
        if label in self.names.paths:
            return self.names.paths[label]
        owners = self.owners.get(label, set())
        if len(owners) != 1:
            return None
        path = next(iter(owners))
        if path == "amount" and label.startswith("合同"):
            return path
        if path == "sign_date" and label.startswith("签"):
            return path
        return path if path == "contract_no" else None

    def side_fields(self, pairs: list[tuple[str, str, str]]) -> set[str]:
        """Return eligible value cell IDs for one complete key/value contract summary."""
        metadata = {"项目名称", "签订地点"}
        seen: set[str] = set()
        fields: dict[str, str] = {}
        for cell_id, title, value in pairs:
            label = fold_brackets(title.strip().rstrip(":：").rstrip())
            reading = fold_brackets(value.strip().rstrip(":：").rstrip())
            if not reading or reading in metadata or self.form_path(reading) or label in seen:
                return set()
            seen.add(label)
            if label in metadata:
                continue
            path = self.form_path(label)
            if not path or path in fields:
                return set()
            fields[path] = cell_id
        if len(fields) < 2 or not ("contract_no" in fields or {"party_a", "party_b"} <= fields.keys()):
            return set()
        return set(fields.values())

    def last_scope(self, text: str) -> frozenset[str] | None:
        """Owners of the scope cue that ends last in ``text`` (longest cue wins at equal end)."""
        text = fold_brackets(text)
        best: tuple[int, int, frozenset[str]] | None = None
        for cue, paths in self.scopes.items():
            i = text.rfind(cue)
            if i >= 0 and (best is None or (i + len(cue), len(cue)) > best[:2]):
                best = (i + len(cue), len(cue), frozenset(paths))
        return best[2] if best else None

    def standalone(self, text: str, label: str, start: int) -> bool:
        # A footer such as 金额核对 is a navigation heading. A literal colon,
        # figure, or a separate value after the heading still needs evaluation.
        if self.purchase_contract and self.owners.get(label) == {"amount"}:
            tail = text[start + len(label) :]
            if len(tail) <= 40 and re.fullmatch(
                r"\s*(?:核对|核验|审核|校验|复核|对账|检查)(?:记录|情况|清单|表|提示)?\s*[。.]?\s*", tail
            ):
                return False
        if self.purchase_contract and label.endswith("合同号") and text.startswith("码", start + len(label)):
            return False
        if not self.receipt:
            return True
        end = start + len(label)
        if start and (text[start - 1].isalpha() or text[start - 1] == "_"):
            return False
        if label.isascii() and end < len(text) and text[end].isascii() and text[end].isalpha():
            return False
        return not any(len(other) > len(label) and text.startswith(other, start) for other in self.ordered)

    def nearest_before(self, text: str, pos: int) -> tuple[str, int] | None:
        """The label ending closest before ``pos`` (longest label wins at equal end)."""
        text = fold_brackets(text)
        if self.purchase_contract:
            text = identity_labels(text)
        best: tuple[str, int] | None = None
        for lab in self.ordered:
            start = text.rfind(lab, 0, pos)
            while start >= 0 and not self.standalone(text, lab, start):
                start = text.rfind(lab, 0, start)
            if start < 0:
                continue
            end = start + len(lab)
            best_end = best[1] + len(best[0]) if best else -1
            if end > best_end or (end == best_end and best is not None and len(lab) > len(best[0])):
                best = (lab, start)
        return best

    def contains(self, text: str) -> list[str]:
        text = fold_brackets(text)
        if self.purchase_contract:
            text = identity_labels(text)
        if self.receipt:
            return [
                lab
                for lab in self.ordered
                if (offset := text.find(lab)) >= 0 and self.standalone(text, lab, offset)
            ]
        return [lab for lab in self.ordered if lab in text]


@dataclass(frozen=True)
class GroundingContext:
    rev: DocumentRevision
    page_artifacts: dict[int, str]
    labels: Labels
    atoms: dict[str, Atom]
    previous_line: dict[str, Atom]
    word_children: dict[str, list[Atom]]
    cell_lines: dict[str, list[Atom]]
    headers: dict[tuple[str, int], list[Atom]]  # (table_id, col) -> header cells above data rows
    section_cues: dict[int, list[tuple[Box, frozenset[str]]]] = field(default_factory=dict)
    combined_pages: frozenset[int] = frozenset()
    next_line: dict[str, Atom] = field(default_factory=dict)

    @cached_property
    def contract_forms(self) -> dict[str, str]:
        from omniocr.relations.table_header import resolve_all

        result = {}
        for model in resolve_all(self.rev.pages):
            pairs = side_headers(model, self.atoms)
            eligible = self.labels.side_fields(
                [(value, model.cells[key].text, model.cells[value].text) for value, key in pairs.items()]
            )
            if eligible:
                result.update({value: pairs[value] for value in eligible})
                continue
            result.update(form_headers(model, self.atoms))
        return result

    @classmethod
    def build(
        cls, rev: DocumentRevision, page_artifacts: dict[int, str], schema: CompiledSchema
    ) -> GroundingContext:
        atoms = rev.atom_index()
        prev: dict[str, Atom] = {}
        words: dict[str, list[Atom]] = {}
        cell_lines: dict[str, list[Atom]] = {}
        headers: dict[tuple[str, int], list[Atom]] = {}
        labels = Labels(schema)
        cues: dict[int, list[tuple[Box, frozenset[str]]]] = {}
        for page in rev.pages:
            lines = sorted(
                (a for a in page.atoms if a.is_text_unit),
                key=lambda a: (a.parent_id or "", a.reading_order),
            )
            for a, b in zip(lines, lines[1:], strict=False):
                if a.parent_id == b.parent_id:
                    prev[b.atom_id] = a
            for a in page.atoms:
                if a.kind == "word" and a.parent_id:
                    words.setdefault(a.parent_id, []).append(a)
                if a.is_text_unit and a.parent_id and atoms[a.parent_id].kind == "cell":
                    cell_lines.setdefault(a.parent_id, []).append(a)
                if a.kind == "cell" and (a.attributes.get("header") is True or a.attributes.get("row") == 0):
                    headers.setdefault((a.parent_id or "", int(a.attributes.get("col") or 0)), []).append(a)
                box = _box(a)
                if a.is_text_unit and box is not None and _vertical(box, a.text):
                    scope = labels.last_scope(a.text)
                    if scope is not None:
                        cues.setdefault(page.page_index, []).append((box, scope))
        combined = frozenset(
            page.page_index
            for page in rev.pages
            if (scan := page.deskew)
            and scan.recovery_artifact_id
            and (decision := scan.recovery)
            and decision.method != LEGACY_RECOVERY
            and decision.applied
            and (scan.angle_ccw or (decision.length and decision.red_pixels))
        )
        return cls(
            rev,
            page_artifacts,
            labels,
            atoms,
            prev,
            words,
            cell_lines,
            headers,
            cues,
            combined,
            {before.atom_id: atoms[after] for after, before in prev.items()},
        )


def span_evidence(ctx: GroundingContext, atom: Atom, start: int, end: int) -> EvidenceRef:
    """Finest atom that exactly carries [start, end) of ``atom`` (a word when one matches exactly)."""
    assert atom.text_span is not None
    s0 = atom.text_span[0]
    target = atom
    for w in ctx.word_children.get(atom.atom_id, []):
        if w.text_span == (s0 + start, s0 + end):
            target = w
            break
    span = (s0 + start, s0 + end)
    return EvidenceRef(
        document_id=ctx.rev.document_id,
        revision=ctx.rev.revision,
        page_index=target.page_index,
        atom_id=target.atom_id,
        source_sha256=ctx.rev.source_sha256,
        candidate_id=target.candidate_ids[0] if target.candidate_ids else None,
        artifact_id=ctx.page_artifacts.get(target.page_index, ""),
        transform_chain_id=None,
        text_span=span,
        text_stream_id=ctx.rev.text_stream_id,
        polygon=target.polygon,
        granularity=target.granularity,
        localization=target.localization,
        error_bound_px=target.error_bound_px,
    )


def _whole_value(text: str, start: int, end: int, f: CompiledField) -> bool:
    """Check adjacent source characters without folding or shifting evidence offsets."""
    typed = f.type in ("number", "integer", "date")
    identifier = f.semantics.normalizer in ("identifier", "digits", "contract_code_v1")
    if not typed and not identifier:
        return True
    if f.type == "date":
        full_date = DATE_TOKEN.match(text, start)
        if (
            full_date
            and full_date.end() > end
            and not same_value(normalize(full_date[0], f), normalize(text[start:end], f), f)
        ):
            return False
    if f.type in ("number", "integer"):
        if f.path == "amount" and f.semantics.unit == "CNY" and clipped_amount(text, start, end):
            return False
        if clipped_currency_conflict(text, start, end, f.semantics.unit):
            return False
        if clipped_numeric_modifier(text, start) or clipped_number_gap(text, start, end):
            return False
    left = nfkc(text[start - 1]) if start else ""
    right = nfkc(text[end]) if end < len(text) else ""
    if any(ch.isdigit() or (ch.isascii() and ch.isalpha()) for ch in (left, right)):
        return False
    if f.path == "contract_no" and identifier:
        if (
            left == "("
            and right == ")"
            and re.fullmatch(r"[0-9]{4}", text[start:end])
            and text[end + 1 : end + 2].isalpha()
        ):
            return False
        # The variant is part of the identifier, even when OCR lost its closing bracket.
        if right == "(" and re.match(r"[A-Za-z]", text[end + 1 : end + 2]):
            return False
        # A model must not clip a Han prefix or an attached suffix to fit an ASCII schema.
        if left.isalpha() and not any(
            identity_labels(text[:start]).endswith(alias) for alias in f.semantics.aliases
        ):
            return False
        if right.isalpha() or left in {"_", "/"} or right in {"-", "_", "/"}:
            return False
    if left and left in "+-−":
        return False
    if (
        f.type == "date"
        and (text[start:end].endswith("日") or f.path == "sign_date" and signing_tail(text[end:]))
        and text[end:].startswith(
            ("，签订地点", "，签约地点", "，签署地点", ",签订地点", ",签约地点", ",签署地点")
        )
    ):
        return True
    separators = ",./-_" if identifier or f.type == "date" else ",."
    if left and left in separators and start >= 2 and text[start - 2].isalnum():
        return False
    if right == "," and f.path == "sign_date" and next_signing(text[end + 1 :]):
        return True
    if right == "," and f.path == "contract_no" and identifier and follows_number(text[end + 1 :]):
        return True
    if (
        right == ","
        and f.path == "amount"
        and f.semantics.unit == "CNY"
        and len(text) - start <= 512
        and (
            before_tax_clause(fold_brackets(text[start:])) == text[start:end]
            or ((pair := figures_first_pair(fold_brackets(text))) and pair[:2] == (start, end))
        )
    ):
        return True
    return not (right and right in separators and end + 1 < len(text) and text[end + 1].isalnum())


def _locations(
    text: str, value: str, quote: str | None, f: CompiledField, want: Norm, lo: int, hi: int
) -> Iterator[tuple[int, int, Kind]]:
    for needle in dict.fromkeys((quote, value)):
        if needle:
            got = normalize(needle, f)
            if not (same_value(got, want, f) or (want.value is None and needle == value)):
                continue
            pos = text.find(needle, lo, hi)
            while pos >= 0:
                end = pos + len(needle)
                if _whole_value(text, pos, end, f):
                    yield pos, end, "literal" if needle == value else "normalized"
                pos = text.find(needle, pos + 1, hi)
    token_re = NUMBER_TOKEN if f.type in ("number", "integer") else DATE_TOKEN if f.type == "date" else None
    if token_re is not None and want.value is not None:
        for m in token_re.finditer(text, lo, hi):
            tok = m.group(0).strip()
            start = m.start() + len(m.group(0)) - len(m.group(0).lstrip())
            end = start + len(tok)
            if _whole_value(text, start, end, f) and same_value(normalize(tok, f), want, f):
                yield start, end, "normalized"


def _array_of(path: str) -> str | None:
    i = path.rfind("[]")
    return path[:i] if i >= 0 else None


BLOCKING_ROLE = ("ROLE_MISMATCH", "ROLE_AMBIGUOUS")


def _contract_role_conflict(text: str, label: str, start: int, path: str) -> bool:
    """A generic label embedded in a qualified subtotal or milestone belongs to that other field."""
    if path not in {"amount", "sign_date", "contract_no"}:
        return False
    if path in {"sign_date", "contract_no"}:
        text = identity_labels(text)
    prefix = "".join(nfkc(text[:start]).lower().split())
    if not prefix:
        return False
    if path == "contract_no":
        return historical_number(prefix) or referenced_contract(prefix)
    if path == "amount":
        if qualified_total_prefix(prefix):
            return True
        # An instalment can put its percentage before the label, outside a model's quote.
        if re.search(r"(?:%|百分之[零〇一二三四五六七八九十百点0-9.]{1,12})的?本?$", prefix):
            return True
        clause = re.split("[。;；,，]", prefix[-96:])[-1]
        if historical_price(clause + label) or price_limit(clause + label):
            return True
        if re.search(
            r"(?:预计|拟|暂估|暂定|计划|预估)(?:变更后|调整后|修订后|修改后|更正后)?的?本?$", clause
        ):
            return True
        if re.search(r"[壹贰叁肆伍陆柒捌玖拾佰仟]元[整正]?[)]?[。.]$", prefix):
            return True
        if label.startswith("合同") and re.fullmatch(
            r"(?:[0-9]{1,2}(?:[.][0-9]{1,2}){1,3}[、.]?)?本", prefix
        ):
            return False
        if label.startswith("合同") and (clause in {"本", "现"} or changed_price_label(clause)):
            return False
        if label.startswith(("合同含税", "合同价税合计")) and prefix[-1].isalpha():
            return True
        if re.search(
            r"(?:首期|第[一二三四五六七八九十0-9]+期|尾款|单价|分期|预付|不含税)(?:款|含税)?(?:总|合计)?$",
            prefix,
        ):
            return True
        if label.startswith(("合同价款", "合同总价")) and prefix[-1].isalpha():
            return True
        if prefix.endswith(
            ("未税", "不含税", "税前", "预付", "预付款", "已付", "未付", "分期", "原", "预计", "暂估", "暂定")
        ):
            return True
        if label in {"金额", "Amount"} and prefix[-1].isalpha():
            return not prefix.endswith(("总", "合计", "总计", "成交", "含税", "contract", "total"))
    if path == "sign_date" and (qualified_signing(prefix) or other_date_label(prefix)):
        return True
    if path == "sign_date" and label == "Date":
        return prefix[-1].isalpha() and not prefix.endswith(
            ("signing", "signature", "signed", "execution", "contract")
        )
    return False


def _total_row(ctx: GroundingContext, atom: Atom) -> bool:
    prev = ctx.previous_line.get(atom.atom_id)
    if (
        not prev
        or prev.text.strip() != "合计"
        or not prev.text_span
        or not atom.text_span
        or prev.text_span[1] > atom.text_span[0]
        or atom.page_index not in ctx.page_artifacts
        or not (left := _box(prev))
        or not (right := _box(atom))
    ):
        return False
    h = max(left[3] - left[1], right[3] - right[1])
    if (
        h <= 0
        or min(left[3], right[3]) - max(left[1], right[1]) < 0.65 * h
        or not 0 <= right[0] - left[2] <= 6 * h
    ):
        return False
    # Do not carry a header across another total or parent block.
    headers = ["金额（元）", "单价（元）", "数量"]
    for _ in range(80):
        before = ctx.previous_line.get(prev.atom_id)
        if not before or before.text.strip().endswith("合计"):
            return False
        if fold_brackets(before.text.strip()) == headers[0]:
            headers.pop(0)
            if not headers:
                return True
        prev = before
    return False


_WRITTEN_CLAUSE = re.compile(
    r"\s*(?:（?[一二三四五六七八九十]{0,3}）)?合同价款为（大写）\s*[:：]\s*"
    r"([零壹贰叁肆伍陆柒捌玖拾佰仟万亿元圆角分整正]{2,50})[。.]?\s*"
)


def procurement_words(ctx: GroundingContext, atom: Atom) -> tuple[Atom, int, int] | None:
    """Link an isolated total to an explicit price clause in the same page and block."""
    prev = ctx.previous_line.get(atom.atom_id)
    if (
        not prev
        or fold_brackets(prev.text.strip()) != "总价（元）"
        or not PRICE_CELL.fullmatch(atom.text)
        or not atom.text_span
        or not prev.text_span
        or prev.text_span[1] > atom.text_span[0]
        or atom.page_index not in ctx.page_artifacts
        or not (left := _box(prev))
        or not (right := _box(atom))
    ):
        return None
    h = max(left[3] - left[1], right[3] - right[1])
    if (
        h <= 0
        or min(left[3], right[3]) - max(left[1], right[1]) < 0.65 * h
        or not 0 <= right[0] - left[2] <= 32 * h
    ):
        return None
    headers = ["合计（元）", "单价（元）", "数量"]
    for _ in range(80):
        before = ctx.previous_line.get(prev.atom_id)
        if not before:
            return None
        text = fold_brackets(before.text.strip())
        if text in ("总价（元）", "合计", "小计"):
            return None
        if text == headers[0]:
            headers.pop(0)
            if not headers:
                break
        prev = before
    if headers:
        return None
    cursor = atom
    pair = None
    for _ in range(80):
        after = ctx.next_line.get(cursor.atom_id)
        if not after:
            break
        text = fold_brackets(after.text.strip())
        if text in ("总价（元）", "合计（元）") or "合同编号" in text:
            return None
        if "合同价款为（大写）" in text:
            match = _WRITTEN_CLAUSE.fullmatch(fold_brackets(after.text))
            if pair or not match or not after.text_span or not after.polygon:
                return None
            pair = (after, match.start(1), match.end(1))
        cursor = after
    return pair


def _above_price(ctx: GroundingContext, atom: Atom) -> Atom | None:
    """Two adjacent, vertically close lines in the same column and block, never different cells."""
    prev = ctx.previous_line.get(atom.atom_id)
    if (
        not prev
        or not prev.text_span
        or not atom.text_span
        or prev.page_index != atom.page_index
        or prev.parent_id != atom.parent_id
        or prev.reading_order >= atom.reading_order
        or prev.text_span[1] > atom.text_span[0]
        or atom.page_index not in ctx.page_artifacts
    ):
        return None
    return prev if _aligned_lines(prev, atom) else None


def total_neighbor(ctx: GroundingContext, atom: Atom) -> tuple[Atom, tuple[int, int, int, int]] | None:
    nxt = ctx.next_line.get(atom.atom_id)
    if (
        not nxt
        or nxt.parent_id != atom.parent_id
        or nxt.page_index != atom.page_index
        or not atom.text_span
        or not nxt.text_span
        or atom.text_span[1] > nxt.text_span[0]
        or atom.reading_order >= nxt.reading_order
        or atom.page_index not in ctx.page_artifacts
    ):
        return None
    pair = total_continuation(fold_brackets(atom.text), fold_brackets(nxt.text))
    if pair and _aligned_lines(atom, nxt):
        return nxt, pair
    return None


def _aligned_lines(prev: Atom, atom: Atom) -> bool:
    return aligned_boxes(_box(prev), _box(atom))


def aligned_boxes(top: Box | None, bottom: Box | None) -> bool:
    if not top or not bottom:
        return False
    height = min(top[3] - top[1], bottom[3] - bottom[1])
    width = min(top[2] - top[0], bottom[2] - bottom[0])
    gap = bottom[1] - top[3]
    overlap = min(top[2], bottom[2]) - max(top[0], bottom[0])
    return height > 0 and width > 0 and -0.2 * height <= gap <= 2 * height and overlap >= width * 0.5


def lump_spans(
    rev: DocumentRevision, line: Atom, following: Atom | None
) -> tuple[int, int, int, int, int] | None:
    first = fold_brackets(line.text)
    if inline := lump_sum(first):
        return inline
    if (
        not following
        or not line.text_span
        or not following.text_span
        or line.page_index != following.page_index
        or line.parent_id != following.parent_id
        or not 0 <= following.text_span[0] - line.text_span[1] <= 4
        or rev.text[line.text_span[1] : following.text_span[0]].strip()
        or not _aligned_lines(line, following)
    ):
        return None
    return lump_sum(first, fold_brackets(following.text))


def agreement_neighbor(ctx: GroundingContext, atom: Atom) -> tuple[AgreementFee, Atom | None] | None:
    if AGREEMENT_FEE not in atom.text or atom.page_index not in ctx.page_artifacts:
        return None
    first = fold_brackets(atom.text)
    if fee := agreement_fee(first):
        return fee, None
    following = ctx.next_line.get(atom.atom_id)
    if (
        following
        and _above_price(ctx, following) is atom
        and (fee := agreement_fee(first, fold_brackets(following.text)))
    ):
        return fee, following
    return None


def price_neighbor(ctx: GroundingContext, atom: Atom) -> tuple[Atom, tuple[int, int, int, int]] | None:
    prev = _above_price(ctx, atom)
    if prev and (pair := wrapped_price(fold_brackets(prev.text), fold_brackets(atom.text))):
        return prev, pair
    return None


def stacked_neighbor(ctx: GroundingContext, atom: Atom) -> tuple[Atom, Atom, StackedPrice] | None:
    prior = _above_price(ctx, atom)
    if not prior:
        return None
    header = _above_price(ctx, prior)
    windows: list[tuple[Atom, ...]] = [(prior, atom)]
    if header:
        windows.append((header, prior, atom))
    for window in windows:
        if not (pair := stacked_price(tuple(fold_brackets(a.text) for a in window))):
            continue
        if ctx.labels.owners.get(pair.role) != {"amount"}:
            continue
        # Pairwise overlap can bridge adjacent columns via a wide middle row.
        boxes = [_box(a) for a in window]
        bounds = [box for box in boxes if box]
        if min(b[2] for b in bounds) - max(b[0] for b in bounds) >= 0.5 * min(b[2] - b[0] for b in bounds):
            return window[0], window[0] if pair.continuation else window[1], pair
    return None


def detached_neighbor(ctx: GroundingContext, atom: Atom) -> tuple[Atom, Atom, DetachedTax] | None:
    """Bind a separate tax label only immediately below or just to the right of its figures."""
    marker = ctx.next_line.get(atom.atom_id)
    if (
        not marker
        or not atom.parent_id
        or marker.parent_id != atom.parent_id
        or marker.page_index != atom.page_index
        or atom.page_index not in ctx.page_artifacts
        or not atom.text_span
        or not marker.text_span
        or atom.text_span[1] > marker.text_span[0]
        or marker.reading_order <= atom.reading_order
        or marker.localization != "native"
        or atom.localization != "native"
    ):
        return None
    a, b = _box(atom), _box(marker)
    if not a or not b:
        return None
    h = max(a[3] - a[1], b[3] - b[1])
    if h <= 0 or min(a[3] - a[1], b[3] - b[1]) < 0.55 * h:
        return None
    adjacent = min(a[3], b[3]) - max(a[1], b[1]) >= 0.65 * h and -0.1 * h <= b[0] - a[2] <= h
    below = _above_price(ctx, marker) is atom and abs(a[0] - b[0]) <= 2 * h and b[1] - a[3] <= h
    if not adjacent and not below:
        return None
    stem = (fold_brackets(atom.text), fold_brackets(marker.text))
    source = atom
    pair = detached_tax(stem)
    if not pair:
        prior = _above_price(ctx, atom)
        if not prior or prior.localization != "native":
            return None
        source = prior
        pair = detached_tax((fold_brackets(prior.text), *stem))
    if not pair or ctx.labels.owners.get(pair.role) != {"amount"}:
        return None
    return source, marker, pair


def capital_role(ctx: GroundingContext, line: Atom, start: int, end: int) -> str | None:
    """Reconstruct role and boundaries from the revision, including nearby split figures."""
    if not ctx.labels.purchase_contract or line.kind != "line":
        return None
    clause = standalone_capitals(fold_brackets(line.text))
    if not clause or clause[1:] != (start, end) or ctx.labels.owners.get(clause[0]) != {"amount"}:
        return None
    for neighbor in (ctx.previous_line.get(line.atom_id), ctx.next_line.get(line.atom_id)):
        if neighbor is None:
            continue
        edge = "".join(fold_brackets(neighbor.text[:512]).split())
        if re.match(
            r"[，,;；。:：_＿（]*+(?:小写|￥|¥|人民币|[0-9０-９][0-9０-９,，.．]*+(?:元|）|$)|不含税|另计|另付|暂定|单价|每期|另行|[/／])",
            edge,
        ):
            return None
    return clause[0]


def _role(
    ctx: GroundingContext, atom: Atom, pos: int, end: int, f: CompiledField
) -> tuple[list[str], str | None]:
    """Check label ownership for a value at ``pos`` within ``atom``."""
    if not f.semantics.labels:
        return [], None
    cell = atom if atom.kind == "cell" else ctx.atoms.get(atom.parent_id) if atom.parent_id else None
    if (
        ctx.labels.purchase_contract
        and cell is not None
        and cell.kind == "cell"
        and ctx.labels.nearest_before(atom.text, pos) is None
    ):
        header_id = ctx.contract_forms.get(cell.atom_id)
        if not header_id:
            return ["ROLE_MISMATCH:contract_grid"], None
        # Do not ground a cropped model reading or join multiple OCR lines into a value.
        lines = ctx.cell_lines.get(cell.atom_id, [])
        titles = ctx.cell_lines.get(header_id, [])
        intact = overlapping_title(titles)
        if (
            len(lines) > 1
            or any(
                part.attributes.get("superseded_by") or part.attributes.get("split_from") for part in lines
            )
            or (len(titles) > 1 and not intact)
            or any(part.attributes.get("superseded_by") for part in titles)
        ):
            return ["ROLE_MISMATCH:contract_cell"], None
        title = intact or ctx.atoms[header_id].text or " ".join(x.text for x in titles)
        label = fold_brackets(title.strip().rstrip(":：").rstrip())
        if f.path == "sign_date" and (key := ctx.labels.nearest_before(label, len(label))):
            date_label, offset = key
            value = atom.text[pos:end]
            if (
                ctx.labels.owners[date_label] != {"sign_date"}
                or _contract_role_conflict(label, date_label, offset, f.path)
                or clipped_signing(label[offset + len(date_label) :], atom.text[end:])
                or atom.text[:pos].strip()
                or strip_date_party(atom.text.strip()) != value
                or not normalize(value, f).ok
            ):
                return ["ROLE_MISMATCH:contract_cell"], None
            flags = ["CONTRACT_HEADER_CONFLICT"] if intact else []
            if party_date(label, offset, date_label, atom.text[end:]):
                flags.append("DATE_SIGNATORY_ONLY")
            return flags, date_label
        if ctx.labels.form_path(label) != f.path:
            return ["ROLE_MISMATCH:contract_header"], None
        if atom.text.strip() != atom.text[pos:end]:
            return ["ROLE_MISMATCH:contract_cell"], None
        if intact or ctx.atoms[header_id].attributes["row"] == cell.attributes["row"]:
            if (
                f.path in NAME_PATHS
                and ctx.labels.names is not None
                and not any(
                    slot.stacked and (slot.path, slot.start, slot.end) == (f.path, pos, end)
                    for slot in ctx.labels.names.slots(label, atom.text)
                )
            ):
                return ["ROLE_MISMATCH:contract_name"], None
            if not normalize(atom.text[pos:end], f).ok:
                return ["ROLE_MISMATCH:contract_cell"], None
            return (["CONTRACT_HEADER_CONFLICT"] if intact else []), label
    if ctx.labels.names is not None and f.path in NAME_PATHS:
        # Require the entire value in the correct slot, including for model proposals.
        names = ctx.labels.names
        for slot in names.slots(atom.text):
            if (slot.path, slot.start, slot.end) == (f.path, pos, end):
                return [], slot.label
        previous = ctx.previous_line.get(atom.atom_id)
        headers: list[str] = []
        if previous is not None and _aligned_lines(previous, atom):
            headers.append(previous.text)
        if cell is not None and cell.kind == "cell":
            column = ctx.headers.get((cell.parent_id or "", int(cell.attributes.get("col") or 0)), [])
            headers.extend(
                header_label(
                    h.text or " ".join(x.text for x in ctx.cell_lines.get(h.atom_id, [])), ctx.labels.invoice
                )
                for h in column
                if h.atom_id != cell.atom_id
            )
        matches = [
            slot
            for text in headers
            for slot in names.slots(text, atom.text)
            if slot.stacked and (slot.start, slot.end) == (pos, end)
        ]
        if matches and {slot.path for slot in matches} == {f.path}:
            return [], matches[0].label
        return ["ROLE_MISMATCH:contract_name"], None
    if (
        ctx.labels.purchase_contract
        and f.path == "amount"
        and clipped_factor(atom.text, pos, end)
        and normalize(atom.text[pos:end], f).ok
    ):
        return ["ROLE_MISMATCH:price_factor"], None
    if ctx.labels.purchase_contract and f.path == "amount" and (fee := agreement_neighbor(ctx, atom)):
        if fee[0].digits == (pos, end):
            return [], AGREEMENT_FEE
        return ["ROLE_MISMATCH:partial_price"], None
    if (
        ctx.labels.purchase_contract
        and f.path == "amount"
        and (form := printed_total(fold_brackets(atom.text)))
    ):
        if form.digits == (pos, end):
            return [], form.role
        return ["ROLE_MISMATCH:partial_price"], None
    if ctx.labels.purchase_contract and f.path == "amount" and standalone_capitals(fold_brackets(atom.text)):
        if (
            f.type == "number"
            and f.semantics.unit == "CNY"
            and f.semantics.critical
            and (role := capital_role(ctx, atom, pos, end))
        ):
            return [WORDS_ONLY], role
        return ["ROLE_MISMATCH:partial_price"], None
    if ctx.labels.purchase_contract and f.path == "amount" and (detached := detached_neighbor(ctx, atom)):
        if detached[2].digits == (pos, end):
            return [], detached[2].role
        return ["ROLE_MISMATCH:partial_price"], None
    if ctx.labels.purchase_contract and f.path == "amount" and (stack := stacked_neighbor(ctx, atom)):
        if stack[2].digits == (pos, end):
            return [], stack[2].role
        return ["ROLE_MISMATCH:partial_price"], None
    if (
        ctx.labels.purchase_contract
        and f.path == "amount"
        and (lump := lump_spans(ctx.rev, atom, ctx.next_line.get(atom.atom_id)))
    ):
        if f.semantics.unit == "CNY" and lump[:2] == (pos, end):
            return [], "协议费用总额" if "协议费用总额" in atom.text else "合同费用总额"
        return ["ROLE_MISMATCH:unverified_total"], None
    if ctx.labels.purchase_contract and f.path == "amount" and PRICE_CELL.fullmatch(atom.text):
        prev = ctx.previous_line.get(atom.atom_id)
        if prev and fold_brackets(prev.text.strip()) == "总价（元）":
            if (
                f.semantics.unit == "CNY"
                and (pos, end) == (0, len(atom.text))
                and procurement_words(ctx, atom)
            ):
                return [], prev.text.strip()
            return ["ROLE_MISMATCH:unverified_total"], None
    if ctx.labels.purchase_contract and f.path == "amount" and (row := table_price(fold_brackets(atom.text))):
        if f.semantics.unit == "CNY" and row[:2] == (pos, end) and _total_row(ctx, atom):
            return [], "合计"
        return ["ROLE_MISMATCH:unverified_total"], None
    if (
        ctx.labels.purchase_contract
        and f.path == "amount"
        and (paragraph := paragraph_total(fold_brackets(atom.text)))
    ):
        cue = ctx.labels.nearest_before(atom.text, pos)
        if (
            cue
            and ctx.labels.owners[cue[0]] == {"amount"}
            and paragraph[:2] == (pos, end)
            and f.semantics.unit == "CNY"
        ):
            if "合同总金额变更为" in atom.text[:pos]:
                return [], "合同总金额变更为"
            return [], cue[0]
        return ["ROLE_MISMATCH:partial_price"], None
    if ctx.labels.purchase_contract and f.path == "amount" and (continued := total_neighbor(ctx, atom)):
        cue = ctx.labels.nearest_before(atom.text, pos)
        if (
            cue
            and ctx.labels.owners[cue[0]] == {"amount"}
            and continued[1][:2] == (pos, end)
            and f.semantics.unit == "CNY"
        ):
            return [], cue[0]
        return ["ROLE_MISMATCH:partial_price"], None
    if ctx.labels.purchase_contract and f.path == "amount" and (wrapped := price_neighbor(ctx, atom)):
        prior, parts = wrapped
        cue = ctx.labels.nearest_before(prior.text, parts[2])
        if cue and ctx.labels.owners[cue[0]] == {"amount"} and parts[:2] == (pos, end):
            return [], cue[0]
        return ["ROLE_MISMATCH:partial_price"], None
    number = ctx.labels.purchase_contract and f.path == "contract_no"
    signing = ctx.labels.purchase_contract and f.path == "sign_date"
    if signing and not signing_tail(atom.text[end:]):
        # Adjacent fields can share a form line when separated by an explicit key.
        tail = before_signature(strip_date_party(atom.text[end:].strip())).strip()
        following = tail.lstrip("，,；; ").lstrip()
        if (
            tail not in ("", ".")
            and not adjacent_signing(tail)
            and not any(following.startswith((key + "：", key + ":")) for key in ctx.labels.ordered)
        ):
            return ["ROLE_MISMATCH:signing_suffix"], None
    if cell is not None and cell.kind == "cell" and ctx.labels.nearest_before(atom.text, pos) is None:
        hdrs = ctx.headers.get((cell.parent_id or "", int(cell.attributes.get("col") or 0)), [])
        texts = " ".join(
            header_label(
                h.text or " ".join(x.text for x in ctx.cell_lines.get(h.atom_id, [])), ctx.labels.invoice
            )
            for h in hdrs
            if h.atom_id != cell.atom_id
        )
        found = ctx.labels.contains(texts)
        if number and (
            not found
            or atom.text[:pos].strip()
            or fold_brackets(texts).partition(found[0])[2].strip(" :：\t")
        ):
            return ["ROLE_MISMATCH:number_header"], None
        if signing and (
            not found
            or atom.text[:pos].strip()
            or texts[texts.find(found[0]) + len(found[0]) :].strip(" :：\t")
        ):
            return ["ROLE_MISMATCH:signing_header"], None
        if not found:
            if ctx.labels.purchase_contract and f.path == "amount":
                return ["ROLE_MISMATCH:missing_price_header"], None
            return ["HEADER_LABEL_NOT_FOUND"], None
        if (
            ctx.labels.purchase_contract
            and f.path == "amount"
            and (found[0] in CLAUSE_ROLES or historical_price(texts))
        ):
            return ["ROLE_MISMATCH:incomplete_price_clause"], found[0]
        if ctx.labels.purchase_contract and _contract_role_conflict(
            texts, found[0], identity_labels(fold_brackets(texts)).find(found[0]), f.path
        ):
            return ["ROLE_MISMATCH:qualified_label"], found[0]
        if (
            ctx.labels.purchase_contract
            and f.path in {"contract_no", "sign_date"}
            and f.path in ctx.labels.owners[found[0]]
        ):
            offset = identity_labels(fold_brackets(texts)).find(found[0])
            if f.path == "contract_no" and party_number(texts, offset, atom.text[end:]):
                return ["CONTRACT_NUMBER_PARTY_ONLY"], found[0]
            if f.path == "sign_date":
                header = fold_brackets(texts)
                if (normalize(atom.text[pos:end], f).ok or compact_signing_day(atom.text[pos:end])) and (
                    clipped_signing(header[offset + len(found[0]) :], atom.text[end:])
                    or clipped_signing(atom.text[:pos], atom.text[end:])
                ):
                    return ["ROLE_MISMATCH:partial_signing"], found[0]
                if party_date(header, offset, found[0], atom.text[end:]):
                    return ["DATE_SIGNATORY_ONLY"], found[0]
        if (
            ctx.labels.invoice
            and f.path in IDENTITY
            and f.path in ctx.labels.owners[found[0]]
            and invoice_reference(texts, texts.find(found[0]), found[0], atom.text, pos, end)
        ):
            return [REFERENCE], found[0]
        owners = {p for lab in found[:1] for p in ctx.labels.owners[lab]}
        return ([] if f.path in owners else [f"ROLE_MISMATCH:{sorted(owners)[0]}"]), found[0]
    label_text = atom.text
    stacked = False
    hit = ctx.labels.nearest_before(label_text, pos)
    if hit is None and not atom.text[:pos].strip(" :：\t"):
        prev = ctx.previous_line.get(atom.atom_id)
        if prev is not None:
            if (
                ctx.labels.purchase_contract
                and f.path == "amount"
                and re.search(r"大写|[壹贰叁肆伍陆柒捌玖拾佰仟]", prev.text)
            ):
                return ["ROLE_MISMATCH:unpaired_price"], None
            label_text = prev.text
            stacked = True
            hit = ctx.labels.nearest_before(label_text, len(label_text))
    if hit is None:
        if number:
            return ["ROLE_MISMATCH:missing_number_label"], None
        if signing:
            return ["ROLE_MISMATCH:missing_signing_label"], None
        if ctx.labels.purchase_contract and f.path == "amount":
            return ["ROLE_MISMATCH:missing_price_label"], None
        return ["LABEL_NOT_FOUND"], None
    lab = hit[0]
    if number:
        gap = identity_labels(fold_brackets(label_text))[hit[1] + len(lab) : None if stacked else pos]
        if gap.strip(" :：\t　") not in ("", "为") and not (
            lab == "Contract No" and gap.strip(" :：\t") == "."
        ):
            return ["ROLE_MISMATCH:number_prefix"], lab
        if stacked and (prev is None or prev.parent_id != atom.parent_id or not _aligned_lines(prev, atom)):
            return ["ROLE_MISMATCH:number_layout"], lab
    if signing:
        gap = identity_labels(fold_brackets(label_text))[hit[1] + len(lab) : None if stacked else pos]
        if after_format(gap.lstrip()).strip(" :：\t　") not in ("", "为"):
            return ["ROLE_MISMATCH:signing_prefix"], lab
        if stacked and (prev is None or prev.parent_id != atom.parent_id or not _aligned_lines(prev, atom)):
            return ["ROLE_MISMATCH:signing_layout"], lab
    if ctx.labels.purchase_contract and _contract_role_conflict(label_text, lab, hit[1], f.path):
        return ["ROLE_MISMATCH:qualified_label"], lab
    if (
        ctx.labels.purchase_contract
        and f.path == "sign_date"
        and f.path in ctx.labels.owners[lab]
        and (normalize(atom.text[pos:end], f).ok or compact_signing_day(atom.text[pos:end]))
        and clipped_signing(
            fold_brackets(label_text[hit[1] + len(lab) : None if stacked else pos]),
            atom.text[end:],
        )
    ):
        return ["ROLE_MISMATCH:partial_signing"], lab
    if ctx.labels.purchase_contract and f.path == "amount":
        folded = fold_brackets(atom.text)
        pair = (figures_first_pair(folded) or declared_pair(folded)) if not stacked else None
        if lab in CLAUSE_ROLES and not pair:
            return ["ROLE_MISMATCH:incomplete_price_clause"], lab
        if pair and (pos, end) != pair[:2]:
            return ["ROLE_MISMATCH:partial_price"], lab
        prefix = label_text[hit[1] + len(lab) :]
        if not stacked:
            prefix = prefix[: pos - hit[1] - len(lab)]
        if historical_price(prefix + atom.text[pos:end]) or qualified_price(prefix, atom.text[end:]):
            return ["ROLE_MISMATCH:qualified_label"], lab
    if (
        ctx.labels.purchase_contract
        and f.path == "contract_no"
        and not stacked
        and clipped_number(label_text[hit[1] + len(lab) : pos], atom.text[end:])
    ):
        return ["ROLE_MISMATCH:partial_number"], lab
    owners = ctx.labels.owners[lab]
    if f.path in owners:
        if (
            ctx.labels.invoice
            and f.path in IDENTITY
            and invoice_reference(label_text, hit[1], lab, atom.text, pos, end)
        ):
            return [REFERENCE], lab
        rivals = [o for o in owners if o != f.path and _array_of(o) == _array_of(f.path)]
        if not rivals:
            if (
                ctx.labels.purchase_contract
                and f.path == "contract_no"
                and (
                    lab.startswith(("甲方", "乙方"))
                    or party_number(fold_brackets(label_text), hit[1], atom.text[end:])
                )
            ):
                # Keep the complete printed party tag on the review record.
                tagged = fold_brackets(label_text[hit[1] : pos]).strip(" :：\t")
                return ["CONTRACT_NUMBER_PARTY_ONLY"], tagged if ctx.labels.owners.get(tagged) == {
                    "contract_no"
                } else lab
            if (
                ctx.labels.purchase_contract
                and f.path == "sign_date"
                and party_date(fold_brackets(label_text), hit[1], lab, atom.text[end:])
            ):
                return ["DATE_SIGNATORY_ONLY"], lab
            return [], lab
        contextual = ctx.labels.contextual & {f.path, *rivals}
        if not contextual and all(_parent(o) == _parent(f.path) for o in rivals):
            return ["LABEL_SHARED"], lab
        scope = _scope(ctx, atom, pos)

        def owns(path: str) -> bool:
            return scope is not None and (path in scope or _parent(path) in scope)

        others = [o for o in sorted(rivals) if owns(o)]
        if owns(f.path) and not others:
            return [], lab
        if others and not owns(f.path):
            return [f"ROLE_MISMATCH:{others[0]}"], lab
        return [f"ROLE_AMBIGUOUS:{sorted(rivals)[0]}"], lab
    return [f"ROLE_MISMATCH:{sorted(owners)[0]}"], lab


SCOPE_LOOKBACK = 8


def intact_signing(
    ctx: GroundingContext, ref: EvidenceRef, field: CompiledField, label: str, reasons: set[str]
) -> bool:
    """Recheck the owner at the exact cited occurrence, even for repeated identical days."""
    atom = ctx.atoms.get(ref.atom_id)
    if atom and atom.kind == "word" and atom.parent_id:
        atom = ctx.atoms.get(atom.parent_id)
    if not atom or not atom.text_span or not ref.text_span:
        return False
    start, end = (pos - atom.text_span[0] for pos in ref.text_span)
    if not 0 <= start < end <= len(atom.text) or not _whole_value(atom.text, start, end, field):
        return False
    warnings, found = _role(ctx, atom, start, end, field)
    return label == found and set(warnings) <= (reasons & {"DATE_SIGNATORY_ONLY"})


def _parent(path: str) -> str:
    return path.rsplit(".", 1)[0] if "." in path else ""


def _scope(ctx: GroundingContext, atom: Atom, pos: int) -> frozenset[str] | None:
    """Owners of the scope cue that most closely precedes ``pos``: on the line itself, then up to
    ``SCOPE_LOOKBACK`` earlier lines of the same block."""
    found = ctx.labels.last_scope(atom.text[:pos]) or _section_cue(ctx, atom)
    cur = atom
    for _ in range(SCOPE_LOOKBACK):
        if found is not None:
            return found
        prev = ctx.previous_line.get(cur.atom_id)
        if prev is None:
            return None
        found, cur = ctx.labels.last_scope(prev.text), prev
    return found


def _section_cue(ctx: GroundingContext, atom: Atom) -> frozenset[str] | None:
    """Scope of the nearest vertical section label left of ``atom`` whose height spans its centre."""
    box = _box(atom)
    if box is None:
        return None
    if ctx.labels.invoice and atom.kind == "cell" and atom.parent_id:
        table = ctx.atoms.get(atom.parent_id)
        if table and table.attributes.get("grid_agreement") is True and table.attributes.get("rows") == 1:
            left = int(atom.attributes.get("col") or 0) - 1
            neighbors = ctx.headers.get((atom.parent_id, left), [])
            if len(neighbors) != 1:
                return None
            neighbor = neighbors[0]
            label = "".join(neighbor.text.split())
            cue_box = _box(neighbor)
            if (
                label in {"购买方信息", "销售方信息", "购买方", "销售方"}
                and neighbor.attributes.get("content") != "conflict"
                and neighbor.attributes.get("col_span") == 1
                and cue_box
                and _vertical(cue_box, label)
                and abs(cue_box[2] - box[0]) <= 2
                and cue_box[1] <= (box[1] + box[3]) / 2 <= cue_box[3]
            ):
                return ctx.labels.last_scope(label)
            return None
    cy, h = (box[1] + box[3]) / 2, box[3] - box[1]
    best: tuple[float, frozenset[str]] | None = None
    for cue, scope in ctx.section_cues.get(atom.page_index, []):
        if cue[1] <= cy <= cue[3] and cue[2] <= box[0] + h and (best is None or cue[2] > best[0]):
            best = (cue[2], scope)
    return best[1] if best else None


def ground(
    p: Proposal,
    f: CompiledField,
    ctx: GroundingContext,
    norm: Callable[[str, CompiledField], Norm] = normalize,
    *,
    used_identity_spans: set[tuple[str, int, int]] | None = None,
) -> Grounded:
    want = norm(p.value, f)
    out = Grounded()
    if not p.atom_ids:
        out.reasons.append("UNSUPPORTED_NO_EVIDENCE")
        return out
    for aid in p.atom_ids[:MAX_CITED]:
        atom = ctx.atoms.get(aid)
        if atom is None:
            out.reasons.append("UNKNOWN_ATOM")
            continue
        targets = [atom]
        if atom.kind == "cell":
            targets = ctx.cell_lines.get(atom.atom_id, [])
            if (
                ctx.labels.invoice
                and f.path == "line_items[].quantity"
                and atom.attributes.get("measured_integer")
            ):
                # Never ground a substring of the competing, malformed reading.
                targets = [
                    line
                    for line in targets
                    if line.text == atom.attributes["measured_integer"]
                    and line.attributes.get("split_by") == "word_boxes"
                ]
                out.reasons.append("INVOICE_QUANTITY_OVERLAP")
            if (
                not targets
                and atom.text_span
                and atom.candidate_ids
                and atom.attributes.get("content") == "text"
            ):
                targets = [atom]
        elif atom.kind == "word" and atom.parent_id:
            targets = [ctx.atoms[atom.parent_id]]
        found = False
        for t in targets:
            if t.text_span is None:
                continue
            lo, hi = 0, len(t.text)
            if atom.kind == "word":
                if atom.text_span is None:
                    continue
                lo, hi = (offset - t.text_span[0] for offset in atom.text_span)
                if not 0 <= lo < hi <= len(t.text):
                    continue
            rejected_roles: list[str] = []
            for hit in _locations(t.text, p.value, p.quote, f, want, lo, hi):
                # Identical values can occupy two labelled slots on one OCR line.
                # Only the rules provider enumerates occurrences in physical order.
                if (
                    used_identity_spans is not None
                    and (f.path, t.text_span[0] + hit[0], t.text_span[0] + hit[1]) in used_identity_spans
                ):
                    continue
                role_reasons, label = _role(ctx, t, hit[0], hit[1], f)
                if not any(r.startswith(BLOCKING_ROLE) for r in role_reasons):
                    break
                rejected_roles.extend(role_reasons)
            else:
                out.reasons += rejected_roles
                continue
            start, end, kind = hit
            if out.raw is not None and t.text[start:end] != out.raw:
                out.reasons.append("ADDITIONAL_EVIDENCE_TEXT_DIFFERS")
                found = True
                break
            if used_identity_spans is not None:
                used_identity_spans.add((f.path, t.text_span[0] + start, t.text_span[0] + end))
            out.evidence.append(span_evidence(ctx, t, start, end))
            out.reasons += role_reasons
            # A literal name can still contain a character error. Preserve the
            # exact observation and route it to review, without spelling guesses.
            if ctx.labels.purchase_contract and f.path in NAME_PATHS:
                if label and ctx.labels.names and ctx.labels.names.service_label(label):
                    out.reasons.append("CONTRACT_SERVICE_ROLE")
                if f.path == "signer" and label and ContractNames.signing_label(label):
                    out.reasons.append("CONTRACT_SIGNING_ROLE")
                if t.page_index in ctx.combined_pages:
                    out.reasons.append("COMPOUND_SCAN_NAME")
                # A label, colon or neighbouring party on the same line cannot flag this name.
                lo_name, hi_name = t.text_span[0] + start, t.text_span[0] + end
                if any(
                    (
                        word.attributes.get("weak_word_v1") is True
                        or (f.path == "signer" and word.attributes.get("weak_name_word_v2") is True)
                    )
                    and word.text_span
                    and lo_name <= word.text_span[0] < word.text_span[1] <= hi_name
                    for word in ctx.word_children.get(t.atom_id, ())
                ):
                    out.reasons.append("LOW_SCORE_NAME")
            if out.raw is None:
                out.raw, out.kind, out.label = t.text[start:end], kind, label
            found = True
            break
        if not found and not any(r.startswith(BLOCKING_ROLE) for r in out.reasons):
            out.reasons.append("CITED_ATOM_WITHOUT_VALUE")
    if not out.evidence:
        out.reasons.append("UNSUPPORTED_NO_EVIDENCE")
    out.reasons = list(dict.fromkeys(out.reasons))
    return out
