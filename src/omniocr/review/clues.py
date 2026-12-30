"""Manual navigation hints and draft amounts derived only from observed lines."""

import re
from decimal import Decimal
from typing import Any

from omniocr.domain.transcript import transcript_atoms
from omniocr.extraction.contract_date import date_warning, narrative_signing
from omniocr.extraction.contract_price import CLAUSE_ROLES, GROSS_ROLES, historical_price, price_limit
from omniocr.extraction.contract_reference import number_warning
from omniocr.extraction.grouped_price import damaged_group, grouped_whole_hint, wrapped_rows
from omniocr.extraction.grouped_price import split_comparison as split_comparison
from omniocr.extraction.invoice_reference import IDENTITY, invoice_reference

_PRICING_BASIS = ("单价", "费率", "按实结算")
_TERMS = {
    "invoice_no": ("发票号码",),
    "invoice_code": ("发票代码",),
    "issue_date": ("开票日期",),
    "amount": (
        *GROSS_ROLES,
        "合同含税",
        "价税合计",
        "合计金额",
        "含税总价",
        "小写",
        "服务费",
        "人民币",
        "¥",
        "￥",
        "服务报酬总额",
        "报酬",
        "大写",
        "总价",
        "价款",
        "费用",
        "Total",
        *_PRICING_BASIS,
    ),
    "sign_date": (
        "签订日期",
        "签约日期",
        "签署日期",
        "签订时间",
        "签约时间",
        "签署时间",
        "签订地点",
        "签章",
        "Signing Date",
    ),
    "signer": (
        "签字人",
        "签署人",
        "签字",
        "签名",
        "签章",
        "授权代表",
        "法定代表人",
        "Signed by",
        "签署页",
        "委托代理人",
    ),
    "party_a": ("甲方", "委托方", "委托人", "发包人", "采购方", "买方", "Party A"),
    "party_b": ("乙方", "受托方", "受托人", "承包人", "供应商", "卖方", "Party B"),
    "contract_no": ("合同编号", "合同编码", "合同号码", "合同号", "协议编号", "编号", "Contract No"),
}


# A signature slot is useful for navigation even if OCR saw no handwritten name.
_INLINE_SLOT = re.compile(
    r"(?P<term>签字人|签署人|签字|签名|签章|Signed by)(?:或?(?:盖章|签章))?"
    r"(?:[（(](?:甲方|乙方)[）)])?(?:[）)]\s*(?:[:：]|$)|\s*[:：])"
)


_MONEY = re.compile(
    r"(?<![0-9.,，．/])(?:[0-9]{1,3}(?:[，,][0-9]{3})+|[0-9]{1,15})"
    r"(?:[.．][0-9]{2}(?![0-9.．/%％])|[元圆])|[万仟佰拾壹贰叁肆伍陆柒捌玖][元圆]"
)
_CALENDAR = re.compile(
    r"(?:[0-9〇零一二三四五六七八九]{4}[年./-][0-9一二三四五六七八九十]{1,2}[月./-][0-9一二三四五六七八九十]{1,3})"
)
_QUALIFIED = re.compile(r"预计|拟签|预付|保证金|违约金|分期|尾款|税额|税款|税率|[%％]")


def _priority(name: str, text: str, start: int, end: int, following: str) -> int:
    if name in IDENTITY:
        if invoice_reference(text, start, text[start:end], text, end, len(text)):
            return 5
        return 0 if any(c.isdigit() for c in text[end : end + 32]) else 3
    if name == "signer" and text.strip(" （）()") == "签署页":
        return 1
    if name == "contract_no" and number_warning(text):
        return 5
    if name == "sign_date" and date_warning(text):
        return 5
    tail = "".join(text[end : end + 60].split())
    if name in ("amount", "sign_date"):
        pattern = _MONEY if name == "amount" else _CALENDAR
        # A tax rate printed *after* a price does not invalidate its location.
        # Treat prior qualifiers and installment references conservatively.
        prefix = "".join(text[max(0, start - 12) : end].split())
        if _QUALIFIED.search(prefix):
            return 4
        current = pattern.search(tail)
        if current:
            return 4 if _QUALIFIED.search(tail[: current.start()]) else 0
        nearby = "".join(following.split())
        adjacent = pattern.search(nearby)
        if _QUALIFIED.search(tail):
            return 4
        if adjacent:
            return 4 if _QUALIFIED.search(nearby[: adjacent.start()]) else 1
    if name in ("amount", "sign_date", "contract_no") and sum(ch.isdigit() for ch in tail[:32]) >= 3:
        return 2
    return 3


_SIGNATURE = ("签字人", "签署人", "签约人", "签字", "签名", "签章", "Signed by")
_REPRESENTATIVE = ("授权代表", "委托代理人", "授权代理人", "法定代表人", "负责人")
_SIGNATURE_SLOT = re.compile(
    r"(?:[甲乙丙丁]方)?(?:法定代表人(?:（负责人）)?(?:或其?)?)?"
    r"(?:授权代表|委托代理人|授权代理人|负责人|代表)?[（(]?"
    r"(?:签字人|签署人|签约人|签字|签名|签章|Signedby)(?:盖章)?[）)]?"
    r"(?:[（(][甲乙丙丁]方[）)])?(?:[:：].{0,16}|[_＿]*)"
)


def _signer_clues(bundle: dict[str, Any]) -> list[dict[str, Any]] | None:
    """Preserve distinct signature lines, even for two blank labels on the same page."""
    ranked: list[tuple[int, int, int, str, str]] = []
    remaining = 2_000_000
    for page in bundle["document"]["pages"]:
        index = page["page_index"]
        if not _render_available(bundle, page):
            continue
        for atom in _clue_lines(page):
            if atom.get("kind") != "line" or not atom.get("polygon") or not atom.get("atom_id"):
                continue
            text = (atom.get("text") or "")[:2048]
            remaining -= len(text) + 1
            if remaining < 0:
                break
            compact = "".join(text.split())
            # On an explicit signature page, show the related slots together
            # so other pages remain navigable within the six-hint limit.
            if compact.strip("（）()") == "签署页":
                return None
            term = next(
                (t for t in (*_SIGNATURE, *_REPRESENTATIVE, "盖章") if t.replace(" ", "") in compact), None
            )
            if not term:
                continue
            if _SIGNATURE_SLOT.fullmatch(compact) or _INLINE_SLOT.search(text):
                priority = 0
            elif len(compact) <= 32 and not re.search(r"应当|必须|生效|之日|各方|双方|须|[。，；]", compact):
                priority = 1 if term in _SIGNATURE else 2 if term in _REPRESENTATIVE else 3
            else:
                priority = 4
            ranked.append((priority, index, atom.get("reading_order", 0), atom["atom_id"], term))
            if len(ranked) > 6:
                ranked.sort()
                ranked.pop()
        if remaining < 0:
            break
    return [
        {
            "page_index": index,
            "term": term,
            "context_atom": atom,
            "signing_hint": ("slot", "mark", "role", "seal", "clause")[priority],
        }
        for priority, index, _, atom, term in sorted(ranked)
    ]


# Navigation only. A currency occurrence may be a penalty, a unit price or
# a different agreement. Never copy digits or treat the occurrence as a total.
_CURRENCY = re.compile(
    r"(?:人民币|[¥￥])(?=[0-9０-９壹贰叁肆伍陆柒捌玖拾])|"
    r"(?<=[0-9０-９壹贰叁肆伍陆柒捌玖拾佰仟万亿])(?:万元|元|圆)(?!素|件|数据)"
)


def missing_field_clues(
    bundle: dict[str, Any], name: str
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """Explain searchable lines after the same evidence ACL checks as page_clues."""
    clues = page_clues(bundle, name)
    if name not in ("amount", "signer"):
        return clues, None
    pages = bundle["document"]["pages"]
    located = signals = 0
    limited = False
    remaining = 2_000_000
    for page in pages:
        index = page["page_index"]
        if not _render_available(bundle, page):
            continue
        readable = found = False
        for atom in _clue_lines(page):
            if atom.get("kind") != "line" or not atom.get("polygon") or not atom.get("atom_id"):
                continue
            text = atom.get("text") or ""
            if not text:
                continue
            remaining -= min(2048, len(text)) + 1
            if remaining < 0:
                limited = True
                break
            limited |= len(text) > 2048
            compact = "".join(text[:2048].split())
            if not compact:
                continue
            readable = True
            if name == "signer":
                found = bool(_SIGNATURE_SLOT.fullmatch(compact) or _INLINE_SLOT.search(text))
            elif match := _CURRENCY.search(compact):
                found = True
                if len(clues) < 6 and not any(row["page_index"] == index for row in clues):
                    clues.append(
                        {
                            "page_index": index,
                            "term": match[0],
                            "context_atom": atom["atom_id"],
                            "currency_hint": True,
                        }
                    )
            if found:
                break
        located += int(readable)
        signals += int(found)
        if remaining < 0:
            break
    return clues, {"pages": len(pages), "located_pages": located, "signal_pages": signals, "limited": limited}


def _limit_tail(first: dict[str, Any], second: dict[str, Any]) -> bool:
    """A warning only. Never use this relationship to join values or grant evidence."""
    cue = "".join((first.get("text") or "")[:2048].split())
    tail = "".join((second.get("text") or "")[:128].split())
    return bool(
        first.get("parent_id") == second.get("parent_id")
        and first.get("polygon")
        and second.get("polygon")
        and "人民币" in cue
        and "大写" in cue
        and price_limit(cue)
        and re.match(r"^[零壹贰叁肆伍陆柒捌玖拾佰仟万亿元圆整正]{0,45}[（(]?[￥¥]", tail)
    )


def _clue_lines(page: dict[str, Any]) -> list[dict[str, Any]]:
    # Keep an empty barrier at a superseded line, so its neighbours never form a pair.
    atoms = page["atoms"]
    active = transcript_atoms(atoms)
    live = {id(a) for a in active} if active is not atoms else None
    ordered = sorted(
        (a for a in atoms if a["kind"] == "line"),
        key=lambda a: (a.get("reading_order", 0), a.get("atom_id", "")),
    )
    return [a if live is None or id(a) in live else {} for a in ordered]


def _render_available(bundle: dict[str, Any], page: dict[str, Any]) -> bool:
    ref = bundle.get("page_artifacts", {}).get(str(page["page_index"]))
    return bool(ref and page.get("render_artifact_id", ref) == ref and page.get("outcome", "ok") == "ok")


def _fee(first: dict[str, Any], second: dict[str, Any]) -> dict[str, str] | None:
    text = first.get("text") or ""
    if (
        "服务费" not in text
        or len(text) > 512
        or price_limit(text)
        or historical_price(text)
        or _WEAK_ROLE.search("".join(text.split()))
    ):
        return None
    from omniocr.operations.cny_review import wrapped_fee_reading

    return wrapped_fee_reading(first, second)


def _near_signature(lines: list[dict[str, Any]], i: int, text: str) -> bool:
    # A damaged day is still worth inspecting. Never normalize or propose it.
    if (
        len(text) > 40
        or "月" not in text
        or not re.fullmatch(
            r"(?:日期[:：]?)?[0-9０-９]{4}年[0-9０-９]{1,2}月(?:[0-9０-９].?|.[0-9０-９])日",
            "".join(text.split()),
        )
    ):
        return False
    for previous in reversed(lines[max(0, i - 2) : i]):
        if not previous.get("polygon") or previous.get("parent_id") != lines[i].get("parent_id"):
            break
        if re.search(r"签字|签名|签章|授权代表|法定代表人", (previous.get("text") or "")[:256]):
            return True
    return False


def page_clues(bundle: dict[str, Any], name: str) -> list[dict[str, Any]]:
    """Return bounded navigation hints without selecting an extracted value."""
    # A full revision supports line-level navigation and signatory-role hints.
    # For sparse page summaries, group available signature slots by page.
    if name == "signer" and bundle["document"].get("text_stream_id"):
        individual = _signer_clues(bundle)
        if individual is not None:
            return individual
    terms = _TERMS.get(name)
    if not terms:
        return []
    from omniocr.repair.date_band import date_cue
    from omniocr.repair.price_band import price_cue

    mobile_anchors = {
        r["atom_id"]
        for r in bundle.get("repair", {}).get("price_bands" if name == "amount" else "date_bands", [])
        if r.get("engine") == "E10"
    }
    regional = (
        {
            r["atom_id"]: r["page_index"]
            for r in bundle.get("repair", {}).get("price_bands" if name == "amount" else "date_bands", [])
        }
        if name in ("amount", "sign_date")
        else {}
    )
    ranked: list[tuple[tuple[int, int], int, str | None, str, dict[str, Any]]] = []
    warnings: dict[int, str] = {}
    slots: dict[int, list[dict[str, str]]] = {}
    fees: set[tuple[int, str]] = set()
    limits: set[tuple[int, str]] = set()
    remaining = 2_000_000
    for page in bundle["document"]["pages"]:
        index = page["page_index"]
        if not _render_available(bundle, page):
            continue
        best: tuple[int, int] | None = None
        anchor = None
        dates: list[dict[str, str]] = []
        reference = None
        # Use the same per-page reading order as evidence retrieval. A next-line signal
        # improves ranking only and cannot create a cross-line field citation.
        lines = _clue_lines(page)
        limit_tail = -1
        for index_in_page, atom in enumerate(lines):
            if not atom.get("polygon"):
                continue
            text = (atom.get("text") or "")[:2048]
            remaining -= len(text) + 1
            if remaining < 0:
                break
            if name == "sign_date" and atom.get("atom_id"):
                if len(dates) < 4 and _near_signature(lines, index_in_page, text):
                    dates.append({"term": "月", "context_atom": atom["atom_id"]})
                elif reference is None and (verb := narrative_signing(text)):
                    reference = (verb, atom["atom_id"])
            if name == "amount" and index_in_page == limit_tail:
                continue
            if name == "amount" and price_limit(text):
                # Keep the clause available for inspection below plausible totals,
                # without presenting the continuation as a fresh price.
                if index_in_page + 1 < len(lines) and _limit_tail(atom, lines[index_in_page + 1]):
                    limit_tail = index_in_page + 1
                if best is None or best[0] > 2:
                    term = next((term for term in terms if term in text), None)
                    if term and atom.get("atom_id"):
                        best = (2, terms.index(term))
                        anchor = atom["atom_id"]
                        limits.add((index, anchor))
                continue
            if regional.get(atom.get("atom_id")) == index and (
                cue := date_cue(text) if name == "sign_date" else price_cue(text)
            ):
                anchor = atom["atom_id"]
                best = (-2, terms.index(cue[1]))
                break
            # A currency marker on a unit-price line is not a total cue.
            if (
                name == "amount"
                and (basis := next((t for t in _PRICING_BASIS if t in text), None))
                and not any(role in text for role in (*GROSS_ROLES, "总价", "价税合计", "合计金额"))
            ):
                basis_score = (5, terms.index(basis))
                if best is None or basis_score < best:
                    best, anchor = basis_score, atom.get("atom_id")
                continue
            if name == "amount" and index_in_page + 1 < len(lines):
                nxt = lines[index_in_page + 1]
                if _fee(atom, nxt) and (best is None or best > (0, terms.index("服务费"))):
                    anchor = atom["atom_id"]
                    best = (0, terms.index("服务费"))
                    fees.add((index, anchor))
                    continue
                if index not in regional.values() and wrapped_digits(atom, nxt, allow_unreadable=True):
                    role = "服务报酬总额" if "服务报酬总额" in text else "合同价格"
                    best = (-4, terms.index(role))
                    anchor = atom["atom_id"]
                    break
                if (
                    nxt.get("polygon")
                    and nxt.get("parent_id") == atom.get("parent_id")
                    and not (regional and index in regional.values())
                    and "人民币" in "".join(text.split())
                ):
                    following = nxt.get("text") or ""
                    if (
                        split_comparison(text, following)
                        or damaged_group(text, following)
                        or _wrapped_check(atom, nxt)
                    ):
                        best = (-3, terms.index("人民币"))
                    elif reading := _adjacent_price(text, following):
                        if "warning" in reading:
                            warnings[index] = reading["warning"]
                        best = (-1, terms.index("人民币"))
                    if best is not None and best[0] in (-1, -3):
                        anchor = atom.get("atom_id")
                        break
            if name == "signer" and (slot := _INLINE_SLOT.search(text)):
                term = slot["term"]
                atom_id = atom.get("atom_id")
                if best is None or best[0] > 0 or (not anchor and atom_id):
                    best, anchor = (0, terms.index(term)), atom_id
                if atom_id:
                    line_refs = slots.setdefault(index, [])
                    if len(line_refs) < 4 and all(ref["context_atom"] != atom_id for ref in line_refs):
                        line_refs.append({"term": term, "context_atom": atom_id})
                continue
            for rank, term in enumerate(terms):
                pos = text.find(term)
                if pos < 0:
                    continue
                following = ""
                if index_in_page + 1 < len(lines):
                    nxt = lines[index_in_page + 1]
                    if nxt.get("polygon") and nxt.get("parent_id") == atom.get("parent_id"):
                        following = (nxt.get("text") or "")[:60]
                score = (_priority(name, text, pos, pos + len(term), following), rank)
                if best is None or score < best:
                    best = score
                    # Request fresh, bounded context for split prices. This identifier
                    # only locates the label and cannot authorize a field correction.
                    split_label = (
                        name == "amount"
                        and score[0] <= 1
                        and re.search(r"合同|人民币|大写|总价|价款", text)
                        and _MONEY.search("".join(following.split()))
                    )
                    anchor = atom.get("atom_id") if split_label else None
                break
        detail: dict[str, Any] = {}
        if dates and (best is None or best[0] >= 2 or terms[best[1]] == "签章"):
            detail = {"date_context": "signature", "date_lines": dates}
            ranked.append(((1, len(terms)), index, dates[0]["context_atom"], "月", detail))
        elif reference and (best is None or terms[best[1]] == "签章"):
            ranked.append(((5, len(terms)), index, reference[1], reference[0], {"date_context": "reference"}))
        elif best is not None:
            ranked.append((best, index, anchor, terms[best[1]], detail))
        if remaining < 0:
            break
    return [
        {
            "page_index": index,
            "term": term,
            **detail,
            **({"context_atom": atom} if atom else {}),
            **({("date_band" if name == "sign_date" else "price_band"): True} if score[0] == -2 else {}),
            **({"engine": "E10"} if score[0] == -2 and atom in mobile_anchors else {}),
            **({"pricing_basis": True} if name == "amount" and score[0] == 5 else {}),
            **({"split_check": True} if score[0] == -3 else {}),
            **({"signature_lines": slots[index]} if len(slots.get(index, [])) > 1 else {}),
            **({"number_warning": True} if name == "contract_no" and score[0] == 5 else {}),
            **({"date_warning": True} if name == "sign_date" and score[0] == 5 else {}),
            **({"wrapped_digits": True} if score[0] == -4 else {}),
            **(
                {"price_warning": warnings[index]}
                if index in warnings
                else {"price_hint": True}
                if score[0] == -1
                else {}
            ),
            **({"service_fee": True} if atom and (index, atom) in fees else {}),
            **({"price_limit": True} if atom and (index, atom) in limits else {}),
        }
        for score, index, atom, term, detail in sorted(ranked, key=lambda row: row[:2])[:6]
    ]


# Only a navigation/draft aid for reviewers. Do not propose an extracted total
# from adjacent text without a verified label and a reliable role.
_DECIMAL = re.compile(
    r"(?<![\d.,，．/])(?:[0-9]{1,3}(?:[,，][ \t]*[0-9]{3}){1,3}|[0-9]{1,12})"
    r"[.．][0-9]{2}(?![\d.．/%％])"
)
# A separator read as a second dot is ambiguous. Only expose the literal
# sequence for review alongside a verified regional reading, never a number.
_WHOLE_YUAN = re.compile(
    r"(?<![\d.,，．/])(?:[0-9]{1,3}(?:[,，][0-9]{3}){1,3}|[0-9]{1,12})(?![\d.．,，/%％])"
)
_DOUBLE_POINT = re.compile(r"(?<![\d.,，．/])[0-9]{1,3}[.．][0-9]{3}[.．][0-9]{2}(?![\d.．/%％])")
_WEAK_ROLE = re.compile(
    r"预付|分期|支付|首付|尾款|保证金|定金|押金|违约|赔偿|罚金|暂估|暂定|预计|税额|税款|税率|"
    r"不含税|未税|税前|单价|折扣|美元|港币|日元|美金|USD|[€$£%％]"
)


_WRAPPED_HEAD = re.compile(
    r"(?:[0-9]{1,2}(?:[.．][0-9]{1,2}){1,3} *)?本?合同价格为人民币[（(]大写[）)]"
    r"(?P<words>[零壹贰叁肆伍陆柒捌玖拾佰仟万亿任]{1,30}元整)[（(](?P<head>[￥¥][0-9]{1,3})"
)
_WRAPPED_TAIL = re.compile(
    r"(?P<tail>[0-9]{1,9}(?:[.,，．][0-9]{3}){0,3}[.．][0-9]{2})[）)][（(]含税[）)]"
    r"(?:[。]|[，,]该合同价格包括但不限于乙方提供[^0-9￥¥]{0,36})?"
)


# The fraction can break after the decimal point or after the jiao digit.
# Keep the subsequent untaxed clause outside the cited gross amount.
_FEE_HEAD = re.compile(
    r"(?:[0-9]{1,2}(?:[.．][0-9]{1,2}){1,3} *)?(?:技术)?服务报酬总额为[:：]?人民币[（(]大写[）)]"
    r"(?P<words>[零壹贰叁肆伍陆柒捌玖拾佰仟万亿任]{1,30}元整)[_＿]?[（(]"
    r"(?P<head>[￥¥][1-9][0-9]{0,11}[.．][0-9]?)"
)
_FEE_TAIL = re.compile(
    r"(?P<tail>[0-9]{1,2})[）)][（(]含税[）)]"
    r"(?:。|[，,]其中[，,]?不含税价人民币[零壹贰叁肆伍陆柒捌玖拾佰仟万亿任元角分整]{1,48})?"
)


def wrapped_digits(
    first: dict[str, Any], second: dict[str, Any], *, allow_unreadable: bool = False
) -> dict[str, str] | None:
    """Compare literal fragments. Unreadable words are navigation only, with no computed value."""
    label, continuation = first.get("text") or "", second.get("text") or ""
    if len(label) > 512 or len(continuation) > 512:
        return None
    if a := _FEE_HEAD.fullmatch(label):
        b = _FEE_TAIL.fullmatch(continuation)
        if not b or len(a["head"].replace("．", ".").split(".")[1]) + len(b["tail"]) != 2:
            return None
    elif a := _WRAPPED_HEAD.fullmatch(label):
        b = _WRAPPED_TAIL.fullmatch(continuation)
        if not b or _WEAK_ROLE.search(continuation):
            return None
    else:
        return None
    if (
        first.get("parent_id") != second.get("parent_id")
        or first.get("page_index") != second.get("page_index")
        or not first.get("polygon")
        or not second.get("polygon")
    ):
        return None
    from omniocr.domain.geometry import polygon_bbox
    from omniocr.extraction.cny import financial_amount

    top, bottom = polygon_bbox(first["polygon"]), polygon_bbox(second["polygon"])
    height = min(top.ymax - top.ymin, bottom.ymax - bottom.ymin)
    width = min(top.xmax - top.xmin, bottom.xmax - bottom.xmin)
    overlap = min(top.xmax, bottom.xmax) - max(top.xmin, bottom.xmin)
    if (
        min(height, width) <= 0
        or not -0.2 * height <= bottom.ymin - top.ymax <= 2 * height
        or overlap < width / 2
    ):
        return None
    computed = financial_amount(a["words"])
    if not computed:
        if allow_unreadable:
            return {"words": a["words"], "head": a["head"], "tail": b["tail"], "status": "unreadable"}
        return None
    printed = (a["head"][1:] + b["tail"]).replace("，", ",").replace("．", ".")
    status = "mismatch"
    if re.sub("[.,]", "", printed) == computed.replace(".", ""):
        status = "agree" if printed in (computed, f"{Decimal(computed):,.2f}") else "separator"
    return {"words": a["words"], "computed": computed, "head": a["head"], "tail": b["tail"], "status": status}


def split_price(label: str, continuation: str) -> dict[str, str] | None:
    """Only offer a draft if no written amount contradicts the printed digits."""
    reading = _adjacent_price(label, continuation)
    return reading if reading and "warning" not in reading else None


# A closing bracket or 元 alone cannot establish where a price clause ends.
# Allow only a complete ending or a known continuation of a tax-inclusive price.
_PRICE_END = re.compile(
    r"(?:[元圆]整?)?[）)〉》】]?(?:[（(]含税[）)])?"
    r"(?:[，,]税率[:：]?[0-9]{1,2}[%％][。]?|[。]?|"
    r"(?<=[）)])。其中不含税价人民币[（(]大写[）)][零壹贰叁肆伍陆柒捌玖拾佰仟万亿]{1,48}|"
    r"(?<=[）)])[，,]该合同价格包括但不限于乙方提供的?(?:咨(?:询(?:服(?:务)?)?)?|技术服务|服务)?[、。]?)"
)


def _adjacent_price(label: str, continuation: str) -> dict[str, str] | None:
    """Compare only observed text. Do not supply a replacement number on disagreement."""
    if len(label) > 512 or len(continuation) > 512:
        return None
    cue = "".join(label.split())
    if "人民币" not in cue or not re.search(r"大写|[壹贰叁肆伍陆柒捌玖拾佰仟]", cue):
        return None
    if any(label in cue for label in CLAUSE_ROLES):
        cue = re.sub(r"^[0-9]{1,2}(?:[.．][0-9]{1,2}){1,3}(?=[本合技])", "", cue)
    # A trailing currency fragment means the next line may be only the suffix.
    if re.search(r"\d", cue.partition("人民币")[2]):
        return None
    hits = list(_DECIMAL.finditer(continuation))
    if len(hits) != 1:
        return None
    hit = hits[0]
    prefix = "".join(continuation[: hit.start()].split())
    tail = "".join(continuation[hit.end() :].split())
    if (
        len(prefix) > 64
        or historical_price(cue + prefix + tail[:10])
        or price_limit(cue + prefix)
        or price_limit(tail[:8])
        or _WEAK_ROLE.search(cue + prefix)
        or re.search(r"[A-Za-z\d+−\-约~≈<>]", prefix)
        or re.search(r"[0-9][.．][0-9]{2}", cue)
        or not _PRICE_END.fullmatch(tail)
        or (("其中" in tail or "包括" in tail) and not re.search(r"[（(]含税[）)]", tail))
    ):
        return None
    # A damaged marker beside an explicit net-price continuation is not a
    # currency sign. Keep the lines for cross-engine review without a draft.
    if re.search(r"[（(][一-鿿]$", prefix) or re.search(r"其中[，,]?不含税", tail):
        return None
    raw = hit[0]
    value = "".join(raw.split()).replace("，", "").replace(",", "").replace("．", ".")
    # Only compare financial words, never concatenate numeric fragments. Strip
    # printed labels and punctuation, not unexpected OCR characters.
    from omniocr.extraction.cny import financial_amount

    words = cue.partition("人民币")[2] + prefix
    words = re.sub(r"^(?:[（(]大写[）)]|大写)?[:：_＿]*", "", words)
    words = re.sub(r"[，,；;_＿（(]*(?:小写[）)]?)?[:：]?[￥¥]?$", "", words)
    if words:
        computed = financial_amount(words)
        if computed is None:
            return {"warning": "unreadable"}
        if Decimal(computed) != Decimal(value):
            return {"warning": "mismatch"}
    return {"raw": raw, "value": value}


def _wrapped_check(first: dict[str, Any], second: dict[str, Any]) -> dict[str, str] | None:
    """Keep page-only evidence separate from the crop and from selectable pairs."""
    from omniocr.repair.mobile_band import _bounds, _same_column

    if (
        not first.get("parent_id")
        or first["parent_id"] != second.get("parent_id")
        or first.get("reading_order", 0) >= second.get("reading_order", 0)
        or first.get("page_index") != second.get("page_index")
        or any(row.get("localization") != "native" for row in (first, second))
    ):
        return None
    boxes = _bounds([first.get("polygon"), second.get("polygon")])
    if not boxes or not _same_column(boxes[0], boxes[1]):
        return None
    if whole := grouped_whole_hint(first["text"], second["text"]):
        return whole
    pair = wrapped_rows(first["text"], second["text"])
    if not pair or "computed" not in pair:
        return None
    head, tail = pair["digits"].split("\n")
    return {
        "head": first["text"].rstrip()[-len(head) - 1 :],
        "tail": tail,
        "status": pair["status"],
        "words": pair["words"],
        "computed": pair["computed"],
    }


def attach_price_hints(bundle: dict[str, Any], hits: list[dict[str, Any]], *, drafts: bool = True) -> None:
    """Warn on the selected line. Drafts require both lines in the receipt."""
    available = {h["atom_id"]: h for h in hits if h.get("kind") == "line" and h.get("polygon")}
    for hit in available.values():
        if price_limit((hit.get("text") or "")[:2048]):
            hit["price_limit"] = True
    selected_pages = {h["page_index"] for h in available.values()}
    for page in bundle["document"]["pages"]:
        index = page["page_index"]
        if index not in selected_pages or not _render_available(bundle, page):
            continue
        lines = _clue_lines(page)
        for first, second in zip(lines, lines[1:], strict=False):
            if not first or not second:
                continue
            prev = available.get(first["atom_id"])
            nxt = available.get(second["atom_id"])
            # Only the warning follows a selection of the continuation alone.
            # No text or identifier from an unselected neighbour enters the receipt.
            if (
                nxt
                and nxt["page_index"] == index
                and nxt.get("text") == second.get("text")
                and _limit_tail(first, second)
            ):
                nxt["price_limit"] = True
            if (
                not drafts
                or not prev
                or not nxt
                or first.get("parent_id") != second.get("parent_id")
                or prev["page_index"] != page["page_index"]
                or nxt["page_index"] != page["page_index"]
                or prev.get("text") != first.get("text")
                or nxt.get("text") != second.get("text")
            ):
                continue
            if prev.get("price_limit") or nxt.get("price_limit"):
                continue
            if check := split_comparison(prev["text"], nxt["text"]) or damaged_group(
                prev["text"], nxt["text"]
            ):
                prev["split_check"] = {**check, "next_atom": nxt["atom_id"]}
            elif (
                prev["polygon"] == first.get("polygon")
                and nxt["polygon"] == second.get("polygon")
                and (wrapped := _wrapped_check(first, second))
                and (
                    wrapped["status"] != "ambiguous"
                    or not wrapped_digits(first, second, allow_unreadable=True)
                )
            ):
                prev["split_check"] = {**wrapped, "next_atom": nxt["atom_id"]}
            elif fee := _fee(first, second):
                prev["service_fee"] = fee
            elif comparison := wrapped_digits(first, second, allow_unreadable=True):
                prev["wrapped_digits"] = {**comparison, "tail_atom": nxt["atom_id"]}
            elif hint := _adjacent_price(prev["text"], nxt["text"]):
                if "warning" in hint:
                    nxt["price_warning"] = hint["warning"]
                    nxt["price_label_atom"] = prev["atom_id"]
                else:
                    nxt["price_hint"] = {**hint, "label_atom": prev["atom_id"]}


def _first_engine(document: dict[str, Any], line: dict[str, Any], page: int, reader: str) -> bool:
    return any(
        c["candidate_id"] in line["candidate_ids"]
        and c["engine_id"] == reader
        and (reader == "E09" or (c.get("localization") == "native" and c.get("polygon") == line["polygon"]))
        and c["page_index"] == page
        and c["granularity"] == "line"
        and c["text"] == line["text"]
        for c in document["candidates"]
    )


# Only compare the literal digit sequence. The original currency glyph and
# punctuation stay visible, and neither half can be used as a numeric draft.
_BROKEN_GROUP = re.compile(
    r"[元圆](?:整|正)\s*+[（(](?P<marker>[¥￥YyＹｙ一-鿿])"
    r"(?P<head>[0-9]{1,3}[,，])\s*+$"
)
_LAST_GROUP = re.compile(
    r"\s*+(?P<tail>[0-9]{3}[.．][0-9]{2})(?:元)?[）)][（(]含税[）)]"
    r"(?:\s*+[。.]?\s*+$|[，,]其中[，,]?不含税(?:价|金额))"
)
_DAMAGED_MARKER = re.compile(
    r"\s*+[一-鿿]?[（(](?P<marker>[一-鿿])"
    r"(?P<value>[0-9]{1,3}[,，][0-9]{3}[.．][0-9]{2})[）)][（(]含税[）)]"
    r"[，,]其中[，,]?不含税(?:价|金额)"
)


def _review_sequence(anchor: dict[str, Any], following: str, digits: str) -> dict[str, str] | None:
    text = anchor["text"]
    if len(text) > 512 or len(following) > 512:
        return None
    parts = text.split("大写")
    if len(parts) != 2 or _WEAK_ROLE.search(parts[1]) or re.search(r"USD|[$€£%％]", following):
        return None
    if (head := _BROKEN_GROUP.search(text)) and (tail := _LAST_GROUP.match(following)):
        raw = head["head"] + "\n" + tail["tail"]
        marker = head["marker"]
        layout = "wrapped"
        prefix = text[: head.start()].split("大写")[1]
    elif text.rstrip().endswith(("元", "圆")) and (single := _DAMAGED_MARKER.match(following)):
        raw = single["value"]
        marker = single["marker"]
        layout = "uncertain"
        prefix = parts[1]
    else:
        return None
    if (
        marker in "负万亿十百千折税扣减约美港日英欧"
        or re.search(r"[0-9０-９+−\-约~≈]", prefix)
        or not re.search("[壹贰叁肆伍陆柒捌玖拾佰仟]", prefix)
    ):
        return None
    return {
        "digits": raw,
        "status": "unclear",
        "digit_layout": layout,
        "sequence_status": "same"
        if re.sub("[^0-9]", "", raw) == re.sub("[^0-9]", "", digits)
        else "different",
        **({"uncertain_marker": marker} if marker not in "¥￥" else {}),
    }


def _decimal_value(text: str) -> Decimal:
    return Decimal("".join(text.split()).replace(",", "").replace("，", "").replace("．", "."))


def compare_price_line(
    document: dict[str, Any],
    hits: list[dict[str, Any]] | None,
    region: dict[str, Any],
    digits: str,
    band_lines: list[str],
    *,
    legacy: bool = False,
) -> dict[str, str] | None:
    """Compare independent page figures inside a verified regional crop. No implicit agreement."""

    from omniocr.extraction.grounding import fold_brackets
    from omniocr.repair.price_band import explicit_total_cue, reading_digest

    x, y, r, b = region["roi"]
    page = region["page_index"]
    lines = sorted(
        (a for p in document["pages"] if p["page_index"] == page for a in p["atoms"] if a["kind"] == "line"),
        key=lambda a: (a.get("reading_order", 0), a["atom_id"]),
    )
    index = next((i for i, a in enumerate(lines) if a["atom_id"] == region["atom_id"]), None)
    if index is None:
        return None
    # None is used only for planning exact required references. Rendering and
    # replay always pass the actual observations, including an empty list.
    allowed = (
        {a["atom_id"]: a for a in lines[index : index + 2]}
        if hits is None
        else {h["atom_id"]: h for h in hits if h["page_index"] == page and h["kind"] == "line"}
    )
    if region["atom_id"] not in allowed:
        return None
    anchor = lines[index]
    cue = "".join(anchor["text"].split())
    role = next((label for label in GROSS_ROLES if label in cue), None)
    if (
        not role
        or not any(role in part for part in band_lines)
        or "人民币" not in cue
        or "大写" not in cue
        or not anchor.get("polygon")
        or anchor.get("localization") != "native"
        or allowed[region["atom_id"]].get("text") != anchor["text"]
    ):
        return None
    section = cue.split(role, 1)[0]
    uncertain_section = False
    if not legacy and not explicit_total_cue(anchor["text"]):
        # Permit a damaged numbering glyph solely for comparing observed figures.
        # Require the same major section, role and intact price lead in both reads.
        broken = re.fullmatch(r"([0-9]{1,2})[.．][?？_□◇。·、．.�]本?", section)
        if not broken or not explicit_total_cue(cue[len(section) :]):
            return None
        if not any(
            explicit_total_cue(part)
            and re.match(rf"^{broken[1]}[.．][0-9]{{1,2}}本?{re.escape(role)}", "".join(part.split()))
            for part in band_lines
        ):
            return None
        uncertain_section = True
    elif not re.fullmatch(r"(?:[0-9]{1,2}(?:[.．][0-9]{1,2}){1,3}[、.]?)?本?", section):
        return None
    prefix = cue.split("人民币", 1)[0]
    if _WEAK_ROLE.search(prefix) or re.search("美元|日元|港币|英镑|欧元|[$€£]", cue):
        return None
    extended_figures = not legacy and region.get("digest") == reading_digest(band_lines)
    # Mobile may corroborate a GLM crop only when its own original page is
    # independently located. A Mobile crop cannot corroborate its own page.
    mobile_only = (
        region.get("engine", "E02") == "E02"
        and extended_figures
        and {c["engine_id"] for c in document["candidates"] if c["page_index"] == page} == {"E10"}
    )
    reader = "E10" if mobile_only else "E09"
    if mobile_only and not _first_engine(document, anchor, page, reader):
        return None
    source = {"engine": reader} if mobile_only else {}
    matches: list[tuple[dict[str, Any], str, str | None]] = []
    anchor_visible = False
    for candidate in lines[index : index + 2]:
        line = allowed.get(candidate["atom_id"])
        if (
            not line
            or candidate.get("parent_id") != anchor.get("parent_id")
            or candidate["localization"] != "native"
        ):
            continue
        polygon = line.get("polygon")
        if not polygon or not all(x <= u <= r and y <= v <= b for u, v in polygon):
            continue
        if candidate["text"] != line.get("text") or candidate["polygon"] != polygon:
            continue
        if candidate is not anchor:
            ax, ay = zip(*anchor["polygon"], strict=True)
            bx, by = zip(*polygon, strict=True)
            height = min(max(ay) - min(ay), max(by) - min(by))
            overlap = min(max(ax), max(bx)) - max(min(ax), min(bx))
            if height <= 0 or not -0.2 * height <= min(by) - max(ay) <= 2 * height or overlap <= 0:
                continue
        if candidate is anchor:
            anchor_visible = True
        elif (
            (region.get("engine") == "E10" or extended_figures)
            and not legacy
            and not uncertain_section
            and anchor_visible
            and not matches
            and anchor.get("parent_id")
            and _first_engine(document, anchor, page, reader)
            and _first_engine(document, candidate, page, reader)
            and (group := split_comparison(anchor["text"], candidate["text"]))
        ):
            # Require the same independent reader on both lines.
            if len([part for part in band_lines if explicit_total_cue(part)]) != 1 or not any(
                explicit_total_cue(part) and "".join(part.split()).split("人民币", 1)[0] == prefix
                for part in band_lines
            ):
                return None
            raw = group["head"][1:] + "\n" + group["tail"]

            return {
                **source,
                "digits": raw,
                "digit_layout": "wrapped",
                "atom_id": candidate["atom_id"],
                "start_atom": anchor["atom_id"],
                "words_status": group["status"],
                "status": "match" if _decimal_value(raw) == _decimal_value(digits) else "mismatch",
            }
        elif (
            extended_figures
            and anchor_visible
            and not matches
            and (comparison := _review_sequence(anchor, candidate["text"], digits))
            and _first_engine(document, anchor, page, reader)
            and _first_engine(document, candidate, page, reader)
        ):
            return {
                **source,
                **comparison,
                "atom_id": candidate["atom_id"],
                "start_atom": anchor["atom_id"],
                **({"section_status": "unclear"} if uncertain_section else {}),
            }
        if candidate is not anchor and re.search(r"\d[，,．.]?$", cue):
            continue
        text = candidate["text"]
        if len(text) > 512:
            continue
        observations = list(_DECIMAL.finditer(text))
        if extended_figures:
            observations.extend(_DOUBLE_POINT.finditer(text))
            observations.extend(_WHOLE_YUAN.finditer(text))
        for found in observations:
            left = "".join(text[: found.start()].split())
            right = "".join(text[found.end() :].split())
            if not re.match(r"^(?:元整?)?[）)][（(]含税[）)](?:$|[。；;，,])", right):
                continue
            if found.re is _WHOLE_YUAN and not (left.endswith(("￥", "¥")) or right.startswith("元")):
                continue
            if candidate is anchor:
                if "大写" not in left:
                    continue
                left = left.split("大写", 1)[1]
            mark = None
            if legacy:
                if candidate is not anchor and not re.fullmatch(r"[（(]?(?:小写[：:]?)?[￥¥]?", left):
                    continue
            else:
                # An uppercase amount may end on the next line. A Y-like mark
                # remains literal and cannot supply a currency or a correction.
                lead = fold_brackets(left)
                if candidate is anchor:
                    lead = lead.removeprefix("）").lstrip(":：")
                prefix_match = re.fullmatch(
                    r"_{0,12}(?:[零壹贰叁肆伍陆柒捌玖拾佰仟万亿]{0,36}[元圆](?:整|正)?)?"
                    r"_{0,12}）?（?(?:小写[：:]?)?(?P<marker>[￥¥YyＹｙ])?",
                    lead,
                )
                if not prefix_match and candidate is anchor and found.re is _DECIMAL:
                    # One unclear uppercase glyph cannot hide a conflicting,
                    # explicitly marked decimal. Never use it to attest agreement.
                    damaged = re.fullmatch(
                        r"(?P<words>[零壹贰叁肆伍陆柒捌玖拾佰仟万亿][一-鿿□�]{2,35})"
                        r"[元圆][整正]（(?P<marker>[￥¥])",
                        lead,
                    )
                    if (
                        damaged
                        and len(re.sub(r"[零壹贰叁肆伍陆柒捌玖拾佰仟万亿]", "", damaged["words"])) == 1
                        and not re.search(r"税|负|付|折|约|预|保|暂|期|扣|另|单价|美元|港币", lead)
                        and _decimal_value(found[0]) != _decimal_value(digits)
                    ):
                        prefix_match = damaged
                if not prefix_match:
                    continue
                symbol = prefix_match["marker"]
                if symbol and symbol not in "￥¥":
                    mark = symbol
            if _WEAK_ROLE.search(left) or re.search(r"[0-9０-９+−\-约~≈]", left):
                continue
            matches.append((candidate, found[0], mark))
    if len(matches) != 1:
        return None
    atom, raw, mark = matches[0]
    if not _first_engine(document, atom, page, reader):
        return None
    if _DOUBLE_POINT.fullmatch(raw):
        # Do not parse, repair or normalize the ambiguous punctuation.
        sequence = re.sub(r"[^0-9]", "", raw)
        regional = re.sub(r"[^0-9]", "", digits)
        return {
            **source,
            "atom_id": atom["atom_id"],
            "digits": raw,
            "status": "unclear",
            "sequence_status": "same" if sequence == regional else "different",
            **({"uncertain_marker": mark} if mark else {}),
            **({"section_status": "unclear"} if uncertain_section else {}),
        }
    first = _decimal_value(raw)
    amount = _decimal_value(digits)
    return {
        **source,
        "atom_id": atom["atom_id"],
        "digits": raw,
        **({"uncertain_marker": mark} if mark else {}),
        **({"section_status": "unclear"} if uncertain_section else {}),
        "status": "match" if first == amount else "mismatch",
    }


def located_price_check(
    bundle: dict[str, Any], primary: str, bands: set[str], pages: set[int] | None
) -> tuple[str, str, dict[str, Any]] | None:
    """Find one gross pair on the cited page or at a verified band, never a replacement value."""
    from omniocr.repair.mobile_band import _bounds, _same_column
    from omniocr.review.amount_pair import page_sources

    if bundle.get("split"):
        return None
    found = None
    for page in bundle["document"]["pages"]:
        index = page["page_index"]
        if (pages is not None and index not in pages) or not bundle["page_artifacts"].get(str(index)):
            continue
        cited = any(a["atom_id"] == primary for a in page["atoms"])
        if not cited and not bands:
            continue
        lines = sorted(
            (a for a in page["atoms"] if a["kind"] == "line"),
            key=lambda row: (row["reading_order"], row["atom_id"]),
        )
        for first, second in zip(lines, lines[1:], strict=False):
            if not cited and first["atom_id"] not in bands:
                continue
            if (
                not first.get("parent_id")
                or first["parent_id"] != second.get("parent_id")
                or first["reading_order"] >= second["reading_order"]
                or any(
                    row.get("page_index") != index
                    or row.get("localization") != "native"
                    or row.get("granularity") != "line"
                    for row in (first, second)
                )
            ):
                continue
            a, b = first["text"], second["text"]
            if not (check := grouped_whole_hint(a, b) or split_comparison(a, b)):
                continue
            boxes = _bounds([first.get("polygon"), second.get("polygon")])
            if not boxes or not _same_column(*boxes):
                continue
            if found:
                return None  # Competing declarations need explicit role review.
            found = first, second, check
    if not found:
        return None
    first, second, check = found
    return (
        first["atom_id"],
        second["atom_id"],
        {
            **check,
            "next_atom": second["atom_id"],
            "page_sources": page_sources(bundle["document"], first, second),
        },
    )
