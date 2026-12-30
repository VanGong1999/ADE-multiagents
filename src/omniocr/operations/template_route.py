"""Versioned, local-only built-in template selection for mixed upload batches.

One vote per independent cue family. A distinctive identifier or title is
mandatory. Never inherit page labels across missing or competing evidence.
The public handoff contains no OCR text, candidate values or executable options.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from omniocr.domain.ir import DocumentRevision
from omniocr.operations.classify import _page_text
from omniocr.relations.continuation import find_continuations
from omniocr.relations.table_header import TableModel, resolve_all
from omniocr.schema.compiler import schema_digest
from omniocr.schema.templates import TEMPLATES

METHOD: Literal["identity-cues-v1"] = "identity-cues-v1"
# A short title has no receipt number. Require a separate complete amount
# line, not an incidental mention, subtotal, or quantity.
_SHORT_TITLES = ("receipt", "收据")
_SHORT_TOTAL = re.compile(
    r"(?:grand total|total|含税合计|含税总计|总计) *(?:: *)?"
    r"(?:(?:cny|rmb|usd|eur|gbp|人民币|[¥$€£]) *)?"
    r"(?:[0-9]{1,3}(?:,[0-9]{3}){1,3}|[0-9]{1,12})(?:\.[0-9]{1,2})?"
    r"(?: *(?:cny|rmb|usd|eur|gbp|元))?"
)

# The first pattern is mandatory. Each additional pattern counts at most once.
CUES = {
    "purchase_contract": (
        r"合同(?:编号|编码|号码)|(?m:^ *(?:本|甲方|乙方)?(?:合同号|协议编号) *: *[a-z0-9])"
        r"|采购(?:供货)?合同|\bcontract (?:no\b|number\b)",
        r"甲方|\bparty a\b",
        r"乙方|\bparty b\b",
        r"(?:^|\n)\s*(?:合同(?:总)?|)(?:金额|总价|价款)|\bamount\b",
        r"签(?:订|署|约)日期|\bsigned by\b",
    ),
    "vat_invoice": (
        r"发票(?:号码|代码)|购买方信息[\s\S]{0,180}销售方信息[\s\S]{0,240}税率/征收率[\s\S]{0,80}价税合计\(大写\)|(?<!开具全额)(?<!开具)增值税(?:专用|普通|电子)?发票",
        r"开票日期",
        r"价税合计",
        r"购买方",
        r"销售方",
    ),
    "purchase_receipt": (
        r"收据编号|采购收据|\breceipt (?:no|number)\b|\bpurchase receipt\b",
        r"商[户戶](?:名[称稱])?|商家|\bmerchant\b",
        r"小计|\bsub ?total\b",
        r"含税合计|总计|(?<!sub )\btotal\b",
        r"税率|\btax rate\b",
    ),
    "certificate": (
        r"证书编号|荣誉证书|证书名称",
        r"获奖者|持证人|姓名",
        r"颁发单位|发证机关",
        r"颁发日期|发证日期",
        r"荣誉称号",
    ),
    "business_license": (
        r"统一社会信用代码(?!\s*/\s*纳税人识别号)|营业执照",
        r"法定代表人",
        r"注册资本",
        r"成立日期",
        r"住所",
    ),
    "red_header_notice": (r"文号", r"发文机关|印发单位", r"印发日期|成文日期", r"收件地址", r"发件地址"),
}
ANNEX = r"^(?:第 *(\d{1,5}) *页 *(?:附件条款|合同附件)|(?:contract )?annex +(\d{1,5})\b)"
Label = Literal[
    "purchase_contract",
    "vat_invoice",
    "purchase_receipt",
    "certificate",
    "business_license",
    "red_header_notice",
]
Reason = Literal["NO_SIGNAL", "FAILED_PAGE", "AMBIGUOUS", "MIXED_DOCUMENT", "MULTIPLE_RECORDS"]


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class PageVote(_Record):
    page_index: int = Field(ge=0)
    label: Label | None
    reason: Reason | None
    matches: dict[Label, int]
    continuation: bool = False
    link_basis: (
        Literal["cover", "same_number", "pagination", "footer", "invoice_table", "invoice_reconciled"] | None
    ) = None

    @model_validator(mode="after")
    def consistent(self) -> PageVote:
        if self.link_basis in ("invoice_table", "invoice_reconciled"):
            if (
                self.page_index == 0
                or not self.continuation
                or self.label != "vat_invoice"
                or self.matches
                or self.reason
            ):
                raise ValueError("invalid invoice continuation")
        elif self.link_basis is not None:
            if (
                self.label != "purchase_contract"
                or self.reason
                or self.continuation != (self.page_index > 0)
                or set(self.matches) - {"purchase_contract"}
                or (
                    self.link_basis == "cover"
                    and (self.page_index or self.matches != {"purchase_contract": 1})
                )
                or (
                    self.link_basis == "same_number"
                    and (self.page_index != 1 or self.matches.get("purchase_contract", 0) < 2)
                )
                or (self.link_basis == "footer" and self.page_index < 2)
                or (self.link_basis == "pagination" and self.page_index == 0)
            ):
                raise ValueError("invalid contract page evidence")
        elif self.continuation:
            if self.label != "purchase_contract" or self.matches or self.reason:
                raise ValueError("invalid continuation")
        elif self.label:
            if (
                self.reason
                or len(self.matches) != 1
                or not 2 <= self.matches.get(self.label, 0) <= len(CUES[self.label])
            ):
                raise ValueError("invalid match")
        elif not self.reason:
            raise ValueError("missing abstention reason")
        return self


class TemplateRoute(_Record):
    method: Literal["identity-cues-v1"] = METHOD
    label: Label | None
    reason: Reason | None
    digest: str | None = Field(pattern=r"^[a-f0-9]{64}$")
    pages: list[PageVote]

    @model_validator(mode="after")
    def consistent(self) -> TemplateRoute:
        if any(p.link_basis in ("invoice_table", "invoice_reconciled") for p in self.pages):
            basis = self.pages[-1].link_basis
            if (
                basis not in ("invoice_table", "invoice_reconciled")
                or self.label != "vat_invoice"
                or any(
                    p.page_index != i or p.link_basis != (basis if i else None)
                    for i, p in enumerate(self.pages)
                )
            ):
                raise ValueError("invalid invoice page chain")
        elif any(p.link_basis for p in self.pages):
            cover = self.pages[0].link_basis == "cover"
            expected = (
                (["cover", "same_number"] + ["footer"] * (len(self.pages) - 2))
                if cover
                else [None] + ["pagination"] * (len(self.pages) - 1)
            )
            if (
                self.label != "purchase_contract"
                or len(self.pages) < 2
                or any(p.page_index != i or p.link_basis != expected[i] for i, p in enumerate(self.pages))
            ):
                raise ValueError("invalid contract page chain")
        if self.label:
            if (
                not self.digest
                or self.reason
                or not self.pages
                or self.pages[0].continuation
                or any(
                    p.label != self.label or (i > 0 and not p.continuation) for i, p in enumerate(self.pages)
                )
            ):
                raise ValueError("template does not match evidence")
        elif not self.reason or self.digest:
            raise ValueError("inconsistent abstention")
        return self


def catalog() -> str:
    return schema_digest(
        {
            "method": METHOD,
            "annex": ANNEX,
            "invoice_table": "numbered-detail-chain-v2",
            "numbered_contract": "complete-chain-v3",
            "short_receipt": [_SHORT_TITLES, _SHORT_TOTAL.pattern, "first-line-one-total-v1"],
            "cues": CUES,
            "templates": {k: schema_digest(TEMPLATES[k]) for k in CUES},
        }
    )


def _clean(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).lower()
    text = re.sub(r"[ \t]+", " ", text)
    return re.sub(r"(?<=[\u3400-\u9fff]) (?=[\u3400-\u9fff])", "", text)


def vote(index: int, text: str, failed: bool = False) -> PageVote:
    if failed:
        return PageVote(page_index=index, label=None, reason="FAILED_PAGE", matches={})
    text = _clean(text)
    matches = {
        name: 1 + sum(bool(re.search(p, text)) for p in other)
        for name, (anchor, *other) in CUES.items()
        if re.search(anchor, text)
    }
    if "purchase_receipt" not in matches and text.lstrip().startswith(_SHORT_TITLES):
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        if (
            lines[0] in _SHORT_TITLES
            and not any(line in _SHORT_TITLES for line in lines[1:])
            and sum(bool(_SHORT_TOTAL.fullmatch(line)) for line in lines[1:]) == 1
        ):
            matches["purchase_receipt"] = 2
    eligible = [k for k, n in matches.items() if n >= 2]
    reason = "AMBIGUOUS" if len(matches) > 1 else None if eligible else "NO_SIGNAL"
    return PageVote.model_validate(
        dict(page_index=index, label=eligible[0] if not reason else None, reason=reason, matches=matches)
    )


_PAGE_COUNT = re.compile(r"(?m)^第 *(\d{1,5}) *页 *共 *(\d{1,5}) *页 *$")
_FOOTER = re.compile(r"\n-\s*第 *(\d{1,5}) *页\s*-$")
_NUMBER = re.compile(r"(?m)^ *合同编号 *[:：] *([A-Za-z0-9][A-Za-z0-9_/-]{3,63}) *$")
_NEW_RECORD = re.compile(
    r"合同(?:编号|编码|号码?)|协议编号|\bcontract (?:no\b|number\b)"
    r"|(?m:^[^\n。,:、]{0,45}(?:合同书|采购(?:供货)?合同) *$)"
    r"|(?m:^ *(?:采购人|供应商|甲方|乙方)(?:\([^\n)]{1,10}\))? *: *\S)"
)


_FRACTION_PAGE = re.compile(r"(?m)^([1-9][0-9]{0,4}) */ *([1-9][0-9]{0,4})$")
_FRAME_ROLE = re.compile(r"(?m)^(?:采购单位|采购人|供货商|供应商) *[(](?:甲方|乙方)[)] *:")


def _signed_fraction_pages(lines: list[str], texts: dict[int, str]) -> bool:
    """A bare fraction can be a quantity. Also require the two exact closing signatures."""
    signatures = set()
    for role, tag in (("采购单位", "甲方"), ("供货商", "乙方")):
        names = re.findall(rf"(?m)^ *{role} *[（(]{tag}[）)] *[:：] *([^:：，。;；\n]{{3,80}})$", texts[0])
        if len(names) != 1 or len(names[0].strip()) < 3:
            return False
        signatures.add(f"{tag}:{names[0].strip()}")
    if len({v.split(":", 1)[1] for v in signatures}) != 2 or len(_FRAME_ROLE.findall(lines[0])) != 2:
        return False
    for i, line in enumerate(lines, 1):
        pages = list(_FRACTION_PAGE.finditer(line))
        if len(pages) != 1 or pages[0].end() != len(line) or pages[0].groups() != (str(i), str(len(lines))):
            return False
        body = line[: pages[0].start()].strip()
        if not body:
            return False
        if i == 1:
            continue
        if i == len(lines):
            other = []
            for part in texts[i - 1].strip().splitlines()[:-1]:
                item = re.sub(r"^(甲方|乙方) *[:：] *", r"\1:", part.strip())
                if item in signatures:
                    signatures.remove(item)
                else:
                    other.append(_clean(part))
            body = "\n".join(other)
        if _NEW_RECORD.search(body) or _FRAME_ROLE.search(body):
            return False
    return not signatures


def _numbered_contract(pages: list[PageVote], texts: dict[int, str]) -> list[PageVote] | None:
    """Verify the entire chain before assigning any continuation labels."""
    if len(pages) < 2 or any(
        p.page_index != i or p.reason == "FAILED_PAGE" or set(p.matches) - {"purchase_contract"}
        for i, p in enumerate(pages)
    ):
        return None
    lines = [_clean(texts[i]).strip() for i in range(len(pages))]
    first = pages[0]
    if first.label == "purchase_contract":
        if len(_NUMBER.findall(texts[0])) != 1 or not all(k in lines[0] for k in ("甲方", "乙方")):
            return None
        if _FRACTION_PAGE.search(lines[0]):
            if not _signed_fraction_pages(lines, texts):
                return None
        else:
            at_top = bool(_PAGE_COUNT.match(lines[0]))
            for n, line in enumerate(lines, 1):
                number = _PAGE_COUNT.search(line)
                if (
                    not number
                    or int(number[1]) != n
                    or int(number[2]) != len(lines)
                    or (number.start() != 0 if at_top else number.end() != len(line))
                    or _PAGE_COUNT.search(line, number.end())
                ):
                    return None
                body = (line[number.end() :] if at_top else line[: number.start()]).strip()
                if not body or (n > 1 and _NEW_RECORD.search(body)):
                    return None
    elif first.matches == {"purchase_contract": 1} and pages[1].label == "purchase_contract":
        # A separate title sheet can supply the same identifier as the full form.
        codes = _NUMBER.findall(texts[0])
        if (
            len(codes) != 1
            or codes != _NUMBER.findall(texts[1])
            or "合同名称" not in lines[0]
            or "采购合同" not in lines[0]
            or not all(k in lines[1] for k in ("甲方", "乙方"))
        ):
            return None
        for n, line in enumerate(lines, 1):
            footer = _FOOTER.search(line)
            if not footer or int(footer[1]) != n or not line[: footer.start()].strip():
                return None
            if n == len(lines) and n > 2:
                # A signature sheet may repeat the parties on the numbered body.
                # Only disregard complete lines with the same literal names.
                stamps = set()
                for role, party in (("采购人", "甲方"), ("供应商", "乙方")):
                    names = re.findall(rf"(?m)^{role}[（(]{party}[）)] *[:：] *([^\n]{{1,80}})$", texts[1])
                    if len(names) == 1:
                        stamps.add(f"{role}(盖章):{names[0]}")
                line = "\n".join(
                    _clean(part)
                    for part in texts[n - 1].splitlines()
                    if part.replace("：", ":").replace("（", "(").replace("）", ")") not in stamps
                )
            if n > 2 and _NEW_RECORD.search(line):
                return None
        first = PageVote(
            page_index=0, label="purchase_contract", reason=None, matches=first.matches, link_basis="cover"
        )
    else:
        return None
    return [
        first,
        *(
            PageVote(
                page_index=i,
                label="purchase_contract",
                reason=None,
                matches=pages[i].matches,
                continuation=True,
                link_basis="pagination"
                if first.link_basis is None
                else ("same_number" if i == 1 else "footer"),
            )
            for i in range(1, len(pages))
        ),
    ]


def _party_grid(rev: DocumentRevision, parties: TableModel, detail: TableModel) -> bool:
    """A distinct one-row buyer/seller box above the first detail table only."""
    if (
        parties.page_index != 0
        or detail.page_index != 0
        or parties.problems
        or (parties.rows, parties.cols) != (1, 4)
        or len(parties.cells) != 4
    ):
        return False
    cells = sorted(parties.cells.values(), key=lambda c: c.col)
    atoms = {a.atom_id: a for a in rev.pages[0].atoms}
    labels = {_clean(c.text).strip() for c in cells[::2]}
    if labels == {""}:
        # Before vertical OCR the two occupied label strips may be unread.
        # Recognize the box only. Never assign buyer or seller by position.
        for c in cells[::2]:
            atom = atoms[c.atom_id]
            if atom.attributes.get("content") != "unread" or not atom.polygon:
                return False
            xs, ys = zip(*atom.polygon, strict=True)
            if not 0 < 2 * (max(xs) - min(xs)) <= max(ys) - min(ys):
                return False
    elif labels != {"购买方信息", "销售方信息"}:
        return False
    tax_ids = set()
    for c in cells[1::2]:
        text = _clean(c.text).strip()
        match = re.fullmatch(r"名称 *: *([^:\n]{1,120})纳税人识别号 *: *([a-z0-9]{15,20})", text)
        if not match or not match[1].strip():
            return False
        tax_ids.add(match[2])
    if len(tax_ids) != 2:
        return False
    top, bottom = atoms[parties.table_id].polygon, atoms[detail.table_id].polygon
    return bool(top and bottom and max(y for _, y in top) <= min(y for _, y in bottom))


def _invoice_sums_match(models: list[TableModel], last_page: str) -> bool:
    """Independent evidence for a missing first serial. Compare all printed amounts in cents."""

    def cents(value: str) -> int | None:
        if not re.fullmatch(r"(?:[0-9]{1,12}|[0-9]{1,3}(?:[,，][0-9]{3}){1,3})[.][0-9]{2}", value):
            return None
        return int(re.sub(r"[,，.]", "", value))

    sums = []
    for leaf, label in (("不含税", "合计金额"), ("税额", "合计税额")):
        total = 0
        for m in models:
            cols = [k for k, path in m.columns.items() if path == ("金额", leaf)]
            if len(cols) != 1 or m.units.get(cols[0]) != "元":
                return False
            cells = [c for c in m.cells.values() if c.col == cols[0] and c.row >= m.header_rows]
            if len(cells) != m.rows - m.header_rows:
                return False
            for cell in cells:
                amount = cents(cell.text.strip())
                if cell.row_span != 1 or cell.col_span != 1 or amount is None:
                    return False
                total += amount
        sums.append((label, total))
    sums.append(("价税合计", sums[0][1] + sums[1][1]))
    for label, expected in sums:
        lines = [line.strip() for line in last_page.splitlines() if label in line]
        if len(lines) != 1:
            return False
        match = re.fullmatch(label + r"(?:（小写）|\(小写\))? *[：:] *[¥￥] *(.{1,20})", lines[0])
        if not match or cents(match[1]) != expected:
            return False
    return sums[0][1] > 0


def _invoice_chain(
    rev: DocumentRevision, pages: list[PageVote], texts: dict[int, str]
) -> Literal["invoice_table", "invoice_reconciled"] | None:
    """A table proposal alone is insufficient to pool invoice fields."""
    if len(pages) < 2 or pages[0].label != "vat_invoice" or pages[0].page_index != 0:
        return None
    if any(p.page_index != i or p.reason != "NO_SIGNAL" or p.matches for i, p in enumerate(pages[1:], 1)):
        return None
    if any(p.outcome != "ok" for p in rev.pages) or "价税合计" not in _clean(texts[len(pages) - 1]):
        return None
    for i, page in enumerate(rev.pages):
        if i < len(pages) - 1 and "价税合计" in _clean(texts[i]):
            return None
        if i and re.search(r"发票(?:号码|代码)|开票日期|购买方|销售方|电子发票", _clean(texts[i])):
            return None
        if any(a.kind == "table" and a.attributes.get("grid_agreement") is False for a in page.atoms):
            return None
        if i and any(a.kind == "cell" and vote(i, a.text).matches for a in page.atoms if a.text):
            return None
    models = resolve_all(rev.pages)
    if len(models) == len(pages) + 1 and _party_grid(rev, models[0], models[1]):
        models = models[1:]
    if len(models) != len(pages):
        return None
    expected = 1
    unreadable_start = False
    for i, m in enumerate(models):
        if (
            m.page_index != i
            or m.problems
            or not m.header_rows
            or m.columns.get(0) != ("序号",)
            or m.units != models[0].units
            or not all(m.columns.values())
            or not any("税额" in path for path in m.columns.values())
        ):
            return None
        serials = {c.row: c for c in m.cells.values() if c.row >= m.header_rows and c.col == 0}
        if not serials:
            return None
        noisy = 0
        for r in range(m.header_rows, m.rows):
            cell = serials.get(r)
            if not cell or cell.col_span != 1 or cell.row_span != 1:
                return None
            serial = _clean(cell.text).strip()
            if serial != str(expected):
                # Both sides of every seam must be exact. Away from a seam,
                # tolerate one trailing OCR glyph among >=10 rows only when
                # the full numeric part matches. Never rewrite the source.
                noisy += 1
                if expected == 1 and len(serials) >= 10 and re.fullmatch(r"[a-z:()|.]{1,5}", serial):
                    # Do not infer a number. All later serials and all three totals
                    # must independently agree before routing can proceed.
                    unreadable_start = True
                elif (
                    unreadable_start
                    or (i and r == m.header_rows)
                    or r == m.rows - 1
                    or len(serials) < 10
                    or noisy > 1
                    or not re.fullmatch(rf"{expected}[a-z]", serial)
                ):
                    return None
            expected += 1
    if unreadable_start and not _invoice_sums_match(models, texts[len(pages) - 1]):
        return None
    links = find_continuations(rev, models)
    if len(links) != len(pages) - 1 or not all(
        d.linked
        and d.features["continuation_cue"]
        and d.features["repeated_header"]
        and "width_deviation" in d.features
        for d in links
    ):
        return None
    return "invoice_reconciled" if unreadable_start else "invoice_table"


def decide(rev: DocumentRevision) -> TemplateRoute:
    texts = _page_text(rev)
    # A full-page form can consist entirely of a provider grid. Use observed
    # cell text only when there is no body. Do not duplicate line-based votes.
    for page in rev.pages:
        if not texts[page.page_index].strip():
            texts[page.page_index] = "\n".join(
                a.text
                for a in page.atoms
                if a.kind == "cell" and a.text_span and not a.attributes.get("superseded_by")
            )
        if not texts[page.page_index].strip() and hasattr(rev, "candidates"):
            # The optical grid may have different topology; route on directly observed
            # text without assigning its values to conflicting cells.
            texts[page.page_index] = "\n".join(
                c.text
                for c in rev.candidates
                if c.page_index == page.page_index
                and c.granularity == "cell"
                and c.engine_id == "E01"
                and (c.engine_version or "").startswith("4.4.6/basic-onnx/")
            )
    pages = [vote(p.page_index, texts[p.page_index], p.outcome == "failed") for p in rev.pages]
    if invoice_basis := _invoice_chain(rev, pages, texts):
        pages = [
            pages[0],
            *(
                PageVote(
                    page_index=i,
                    label="vat_invoice",
                    reason=None,
                    matches={},
                    continuation=True,
                    link_basis=invoice_basis,
                )
                for i in range(1, len(pages))
            ),
        ]
    pages = _numbered_contract(pages, texts) or pages
    # Attach only a contiguous, explicitly numbered contract annex. A new
    # identity cue or even one unexplained page breaks the chain.
    if pages and pages[0].label == "purchase_contract" and pages[0].page_index == 0:
        for i, pg in enumerate(pages[1:], 1):
            if pg.reason != "NO_SIGNAL" or pg.matches or pg.page_index != i:
                break
            m = re.match(ANNEX, _clean(texts[i]).lstrip())
            if not m or int(m[1] or m[2]) != i + 1:
                break
            pages[i] = PageVote(
                page_index=i, label="purchase_contract", reason=None, matches={}, continuation=True
            )
    labels = {p.label for p in pages if p.label}
    reason: Reason | None = None
    if any(p.reason == "FAILED_PAGE" for p in pages):
        reason = "FAILED_PAGE"
    elif any(p.reason == "AMBIGUOUS" for p in pages):
        reason = "AMBIGUOUS"
    elif len(labels) > 1:
        reason = "MIXED_DOCUMENT"
    elif not labels or any(p.label is None for p in pages):
        reason = "NO_SIGNAL"
    elif sum(not p.continuation for p in pages) > 1:
        # Repeated independent headers may be separate invoices of the very
        # same type. Never pool their values under one document-level schema.
        reason = "MULTIPLE_RECORDS"
    label = next(iter(labels)) if not reason else None
    return TemplateRoute(
        label=label, reason=reason, pages=pages, digest=schema_digest(TEMPLATES[label]) if label else None
    )


def selected_options(opts: dict[str, Any], route: TemplateRoute) -> dict[str, Any]:
    if opts.get("template_catalog") != catalog():
        raise ValueError("TEMPLATE_CATALOG_CHANGED")
    if not route.label:
        return opts
    doc = TEMPLATES[route.label]
    if schema_digest(doc) != route.digest:
        raise ValueError("TEMPLATE_DIGEST_CHANGED")
    return {
        **opts,
        "skills": {},
        "schema": {
            "source": "template",
            "name": route.label,
            "version": None,
            "digest": route.digest,
            "document": doc,
        },
    }
