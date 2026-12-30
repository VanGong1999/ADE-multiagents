"""Compare OCR transcriptions across pinned revisions without making acceptance decisions."""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from difflib import SequenceMatcher
from itertools import zip_longest
from typing import Any

from omniocr.domain.first_read import is_local_ocr_id
from omniocr.domain.source_readings import PRINTED_NUMBER
from omniocr.domain.transcript import plain_units, transcript_atoms
from omniocr.extraction.money_context import MoneyContext, money_context, separate_currency
from omniocr.operations.cny_review import cny_review
from omniocr.operations.ocr_sources import FamilyPair, source_issue
from omniocr.operations.split_readings import verified_splits
from omniocr.operations.table_review import table_review

MAX_DETAILS = 500
MAX_REGION_PAIRS = 2_000_000
MAX_REGION_GAPS = 12


@dataclass
class Reading:
    engines: set[str]
    units: list[dict[str, Any]]
    text: str
    complete: bool
    issues: list[dict[str, Any]]


def _reading(page: dict[str, Any], candidates: dict[str, dict[str, Any]]) -> Reading:
    atoms = transcript_atoms(page.get("atoms", []))
    units = [a for a in plain_units(atoms) if a.get("text", "").strip()]
    represented = {a["atom_id"] for a in units} | {a.get("parent_id") for a in units}
    # Record only observed obstacles. Never infer a missing cell's value from a stamp or table.
    issues: dict[str, dict[str, Any]] = {}
    for atom in atoms:
        attrs = atom.get("attributes", {})
        kind = atom["kind"]
        if attrs.get("grid_agreement") is False:
            reason = "grid_mismatch"
        elif attrs.get("table_stream"):
            reason = "table_stream"
        elif kind == "cell" and attrs.get("content") == "conflict":
            reason = "cell_conflict"
        elif (
            kind == "cell"
            and atom.get("candidate_ids")
            and atom.get("text")
            and atom["atom_id"] not in represented
        ):
            reason = "cell_unlinked"
        elif kind == "figure" and attrs.get("chart") is True and not units:
            reason = "chart_no_text"
        elif kind == "stamp" and not units:
            reason = "stamp_no_text"
        else:
            continue
        item = issues.setdefault(reason, {"kind": reason, "count": 0, "atom_id": None})
        item["count"] += 1
        if not item["atom_id"] and atom.get("polygon"):
            item["atom_id"] = atom["atom_id"]
    splits = verified_splits(atoms, units, candidates, page.get("page_index", -1))
    engines = set()
    complete = page.get("outcome") == "ok" and bool(units) and not issues
    for a in units:
        ids = a.get("candidate_ids", [])
        if not ids:
            complete = False
        for cid in ids:
            candidate = candidates.get(cid)
            if not candidate or candidate["page_index"] != page["page_index"]:
                complete = False
                continue
            engines.add(candidate["engine_id"])
            if a.get("attributes", {}).get("split_by") == "word_boxes":
                if a["atom_id"] not in splits:
                    complete = False
            elif candidate.get("text") != a["text"]:
                complete = False
    return Reading(engines, units, "\n".join(a["text"] for a in units), complete, list(issues.values()))


def _anchor(reading: Reading, pos: int) -> dict[str, Any] | None:
    if not reading.units:
        return None
    for a in reading.units:
        # The comparison omits newlines, including those inside a paragraph.
        text = a["text"]
        width = len(text) - text.count("\n")
        if pos < width:
            if "\n" in text:
                offsets = (i for i, char in enumerate(text) if char != "\n")
                pos = next(i for j, i in enumerate(offsets) if j == pos)
            break
        pos -= width
    start = max(0, min(pos, len(a["text"])) - 36)
    return {
        "atom_id": a["atom_id"],
        "excerpt": a["text"][start : start + 96],
        "localization": a.get("localization", "unavailable"),
    }


Number = tuple[dict[str, Any], re.Match[str], MoneyContext]
Box = tuple[float, float, float, float]
MAX_NUMBERS = 256
MAX_NUMBER_DIFFS = 24


def _numbers(reading: Reading) -> list[Number]:
    result: list[Number] = []
    for unit in reading.units:
        for match in PRINTED_NUMBER.finditer(unit["text"]):
            ctx = money_context(unit["text"], *match.span())
            if ctx.prefix and result and result[-1][0] is unit:
                _, prior, previous = result[-1]
                if match.start() - prior.end() <= 64:
                    gap = match.string[prior.end() : match.start()]
                    previous, ctx = separate_currency(gap, previous, ctx)
                    result[-1] = (unit, prior, previous)
            result.append((unit, match, ctx))
            if len(result) > MAX_NUMBERS:
                return result
    return result


def _number_hit(item: Number | None, stamps: list[Box]) -> dict[str, Any] | None:
    if item is None:
        return None
    unit, match, _ = item
    start, end = match.span()
    near_stamp = False
    if stamps and (box := _native_box(unit)):
        x, y = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        near_stamp = any(left <= x <= right and top <= y <= bottom for left, top, right, bottom in stamps)
    return {
        "atom_id": unit["atom_id"],
        "localization": unit.get("localization", "unavailable"),
        **({"stamp_context": True} if near_stamp else {}),
        "before": match.string[max(0, start - 32) : start],
        "number": match.string[start : min(start + 64, end)],
        "clipped": end - start > 64,
        "after": match.string[end : end + 32],
    }


def _native_box(unit: dict[str, Any]) -> Box | None:
    if unit.get("localization") != "native" or not unit.get("polygon"):
        return None
    xs, ys = zip(*unit["polygon"], strict=True)
    box = min(xs), min(ys), max(xs), max(ys)
    return box if box[0] < box[2] and box[1] < box[3] else None


def _overlap(a: Box, b: Box) -> bool:
    # Require half of the smaller extent on both axes. These are unit boxes,
    # never a fabricated digit-level position.
    return all(
        2 * (min(a[k + 2], b[k + 2]) - max(a[k], b[k])) >= min(a[k + 2] - a[k], b[k + 2] - b[k])
        for k in (0, 1)
    )


def _region_gaps(a: Reading, b: Reading, remaining: int, links: dict[str, str]) -> tuple[dict[str, Any], int]:
    """Flag isolated text boxes, never infer that the other engine missed a true value."""
    pairs = len(a.units) * len(b.units)
    if pairs > min(remaining, 250_000):
        return {"region_limited": True}, remaining
    boxes: list[list[Box]] = [[], []]
    for side, reading in enumerate((a, b)):
        for unit in reading.units:
            box = _native_box(unit)
            if box is None:
                return {}, remaining
            boxes[side].append(box)
    # Even partial overlap can represent a split or merged line. Only disjoint
    # boxes qualify. The budget is shared across all pages in the comparison.
    matched: list[set[int]] = [set(), set()]
    # Reuse the bounded overlap pass. Only one-to-one native boxes can
    # supersede a text-order anchor, never split or merged regions.
    overlaps: dict[int, int] = {}
    counts: Counter[int] = Counter()
    for i, (x, y, right, bottom) in enumerate(boxes[0]):
        for j, (u, v, end, lower) in enumerate(boxes[1]):
            if x < end and u < right and y < lower and v < bottom:
                matched[0].add(i)
                matched[1].add(j)
                overlaps[i] = -1 if i in overlaps else j
                counts[j] += 1
    for i, j in overlaps.items():
        if j >= 0 and counts[j] == 1 and _overlap(boxes[0][i], boxes[1][j]):
            links[a.units[i]["atom_id"]] = b.units[j]["atom_id"]
    rows: list[dict[str, Any]] = []
    for index, pair in enumerate(zip_longest(a.units, b.units)):
        for side, unit in enumerate(pair):
            if unit is None or index in matched[side]:
                continue
            if len(rows) == MAX_REGION_GAPS:
                return {"region_gaps": rows, "region_limited": True}, remaining - pairs
            rows.append(
                {
                    "side": ("base", "other")[side],
                    "atom_id": unit["atom_id"],
                    "excerpt": unit["text"][:96],
                    "clipped": len(unit["text"]) > 96,
                }
            )
    return ({"region_gaps": rows} if rows else {}), remaining - pairs


def _align_changes(
    left: list[Number], right: list[Number], same_render: bool
) -> Iterator[tuple[Number | None, Number | None, str]]:
    if not same_render or not left or not right:
        for x, y in zip_longest(left, right):
            yield x, y, "order" if x and y else "single"
        return
    boxes = [_native_box(item[0]) for item in right]
    links: dict[int, list[int]] = {}
    counts: Counter[int] = Counter()
    for i, item in enumerate(left):
        box = _native_box(item[0])
        if box:
            links[i] = [j for j, target in enumerate(boxes) if target and _overlap(box, target)]
            counts.update(links[i])
    paired = set()
    for i, item in enumerate(left):
        hits = links.get(i, [])
        if len(hits) == 1 and counts[hits[0]] == 1:
            paired.add(hits[0])
            yield item, right[hits[0]], "region"
        elif len(left) == len(right) == 1 and (i not in links or boxes[0] is None):
            paired.add(0)
            yield item, right[0], "order"
        else:
            yield item, None, "single"
    for j, item in enumerate(right):
        if j not in paired:
            yield None, item, "single"


def _symbols(left: str, right: str) -> list[str]:
    def parts(text: str) -> tuple[str, str, list[tuple[int, str]]]:
        text = "".join(unicodedata.normalize("NFKC", text).split()).replace("−", "-")
        sign = text[0] if text[0] in "+-" else ""
        rate = text[-1] if text[-1] in "%‰" else ""
        return sign, rate, [(i, c) for i, c in enumerate(text.removeprefix(sign)) if c in ".,"]

    return [
        name
        for name, x, y in zip(("sign", "rate", "separator"), parts(left), parts(right), strict=True)
        if x != y
    ]


def _region_numbers(
    left: list[Number], right: list[Number], links: dict[str, str]
) -> Iterator[tuple[Number, Number]]:
    # A row with several numeric columns does not provide digit-level geometry.
    a = Counter(x[0]["atom_id"] for x in left)
    b = Counter(y[0]["atom_id"] for y in right)
    targets = {y[0]["atom_id"]: y for y in right if b[y[0]["atom_id"]] == 1}
    for x in left:
        src = x[0]["atom_id"]
        if a[src] == 1 and src in links and links[src] in targets:
            y = targets[links[src]]
            # The 256-token cutoff can bisect the final unit.
            if not any(PRINTED_NUMBER.search(m.string, m.end()) for _, m, _ in (x, y)):
                yield x, y


def _changes(
    left: list[Number], right: list[Number], same_render: bool, links: dict[str, str]
) -> Iterator[tuple[Number | None, Number | None, str]]:
    if links:
        used: set[str] = set()
        paired: set[str] = set()
        for x, y in _region_numbers(left, right, links):
            used.add(x[0]["atom_id"])
            paired.add(y[0]["atom_id"])
            if (x[1].group(), x[2]) != (y[1].group(), y[2]):
                yield x, y, "region"
        left = [x for x in left if x[0]["atom_id"] not in used]
        right = [y for y in right if y[0]["atom_id"] not in paired]
    order_only = not same_render or not any(_native_box(n[0]) for n in (*left, *right))
    if order_only and [x[1].group() for x in left] == [y[1].group() for y in right]:
        # Identical digits with changed units: keep ordinal cues, not a
        # deletion/insertion pair caused by matching the unit on another line.
        for x, y in zip(left, right, strict=True):
            if x[2] != y[2]:
                yield x, y, "order"
        return
    # Anchor unchanged runs first, so a missing line does not shift every
    # subsequent number. Keep unmatched sides null, including prefix gaps.
    matcher = SequenceMatcher(
        None,
        [(m.group(), ctx) for _, m, ctx in left],
        [(m.group(), ctx) for _, m, ctx in right],
        autojunk=False,
    )
    for tag, i, j, k, last in matcher.get_opcodes():
        if tag != "equal":
            yield from _align_changes(left[i:j], right[k:last], same_render)


def _number_review(
    a: Reading, b: Reading, first: dict[str, Any], second: dict[str, Any], links: dict[str, str]
) -> dict[str, Any]:
    same_render = bool(first.get("render_sha256")) and first["render_sha256"] == second.get("render_sha256")
    stamps = (
        [
            box
            for pg in (first, second)
            for atom in transcript_atoms(pg.get("atoms", []))
            if atom["kind"] == "stamp" and (box := _native_box(atom))
        ]
        if same_render
        else []
    )
    left, right = _numbers(a), _numbers(b)
    limited = max(len(left), len(right)) > MAX_NUMBERS
    left, right = left[:MAX_NUMBERS], right[:MAX_NUMBERS]
    diffs: list[dict[str, Any]] = []
    for x, y, alignment in _changes(left, right, same_render, links):
        if len(diffs) >= MAX_NUMBER_DIFFS:
            return {"number_diffs": diffs, "number_limited": True}
        money = any(item and item[2].monetary for item in (x, y))
        symbols = []
        if x and y:
            a_ctx, b_ctx = x[2], y[2]
            symbols = _symbols(a_ctx.sign + x[1].group(), b_ctx.sign + y[1].group())
            if (a_ctx.prefix, a_ctx.suffix) != (b_ctx.prefix, b_ctx.suffix):
                symbols.append("currency")
            if a_ctx.scale != b_ctx.scale:
                symbols.append("scale")
            if a_ctx.basis != b_ctx.basis:
                symbols.append("basis")
        diffs.append(
            {
                "base": _number_hit(x, stamps),
                "other": _number_hit(y, stamps),
                "alignment": alignment,
                **({"money": True} if money else {}),
                **({"symbols": symbols} if symbols else {}),
            }
        )
    return {"number_diffs": diffs, "number_limited": limited}


def crosscheck(
    base: dict[str, Any], other: dict[str, Any], families: FamilyPair | None = None
) -> dict[str, Any]:
    """Only name agreement for attributable, disjoint OCR engines on the same physical page."""
    if not base.get("source_sha256") or base["source_sha256"] != other.get("source_sha256"):
        return {"status": "source_mismatch", "counts": {}, "pages": [], "omitted": 0}
    pages = [{p["page_index"]: p for p in d["pages"]} for d in (base, other)]
    sources = [{c["candidate_id"]: c for c in d.get("candidates", [])} for d in (base, other)]
    counts: Counter[str] = Counter()
    totals: Counter[str] = Counter()
    details = []
    table_issue_pages = unconfirmed_changes = 0
    region_budget = MAX_REGION_PAIRS
    page_links: dict[int, dict[str, str]] = {}
    for i in sorted(pages[0].keys() | pages[1].keys()):
        a, b = (_reading(p.get(i, {}), s) for p, s in zip(pages, sources, strict=True))
        issue = None
        base_pos = other_pos = 0
        if not a.units or not b.units:
            status = "missing"
        elif (
            not (a.complete and b.complete)
            or len(a.engines) != 1
            or len(b.engines) != 1
            or not all(map(is_local_ocr_id, a.engines | b.engines))
        ):
            status = "unverified"
        elif a.engines == b.engines:
            status = "same_engine"
        elif a.text == b.text:
            status = "same"
        else:
            left = a.text.replace("\n", "")
            right = b.text.replace("\n", "")
            if "".join(left.split()) == "".join(right.split()):
                status = "spacing"
            elif [c for c in left if c.isdecimal()] != [c for c in right if c.isdecimal()]:
                status = "digits"
            else:
                status = "different"
            pos = next(
                (j for j, (x, y) in enumerate(zip(left, right, strict=False)) if x != y),
                min(len(left), len(right)),
            )
            base_pos = other_pos = min(pos, max(0, min(len(left), len(right)) - 1))
            if status == "digits":
                # Punctuation or headings before the number can differ in length.
                digits_a = [j for j, c in enumerate(left) if c.isdecimal()]
                digits_b = [j for j, c in enumerate(right) if c.isdecimal()]
                mismatch = next(
                    (
                        j
                        for j, (ia, ib) in enumerate(zip(digits_a, digits_b, strict=False))
                        if left[ia] != right[ib]
                    ),
                    min(len(digits_a), len(digits_b)),
                )
                # When one sequence ends, show its last numeric context instead of a
                # potentially unrelated heading from the first textual difference.
                if digits_a:
                    base_pos = digits_a[min(mismatch, len(digits_a) - 1)]
                if digits_b:
                    other_pos = digits_b[min(mismatch, len(digits_b) - 1)]
        if status in {"same", "digits", "different", "spacing"}:
            issue = source_issue(i, next(iter(a.engines)), next(iter(b.engines)), families)
            if issue and status == "same":
                status = "same_engine" if issue == "shared_family" else "unverified"
            elif issue:
                # Preserve discrepancies for review even when agreement would not be independent.
                unconfirmed_changes += 1
        review = None
        anchors = [_anchor(a, base_pos), _anchor(b, other_pos)]
        if not issue and status in {"same", "digits", "different", "spacing"}:
            review = table_review(pages[0][i], pages[1][i], a.units, b.units)
            if review:
                totals.update({k: review[k] for k in ("matched", "changed", "unpaired", "unverified")})
                if review.get("context_count"):
                    totals["context_count"] += review["context_count"]
                    if not review["changed"] and status in {"same", "spacing"}:
                        status = "unverified"
            if review and review["changed"] and status in {"same", "spacing"}:
                status = "different"
                diff = review["diffs"][0]
                anchors = [
                    {
                        "atom_id": diff[k]["atom_id"],
                        "excerpt": diff[k]["text"],
                        "localization": diff[k]["localization"],
                    }
                    for k in ("base", "other")
                ]
        regions: dict[str, Any] = {}
        if (
            not issue
            and status in {"same", "spacing", "digits", "different"}
            and pages[0][i].get("render_sha256")
            and pages[0][i]["render_sha256"] == pages[1][i].get("render_sha256")
        ):
            links: dict[str, str] = {}
            regions, region_budget = _region_gaps(a, b, region_budget, links)
            if (
                links
                and status == "same"
                and any(
                    links.get(u["atom_id"], v["atom_id"]) != v["atom_id"]
                    for u, v in zip(a.units, b.units, strict=False)
                )
            ):
                for x, y in _region_numbers(_numbers(a)[:MAX_NUMBERS], _numbers(b)[:MAX_NUMBERS], links):
                    if (x[1].group(), x[2]) != (y[1].group(), y[2]):
                        digits_x, digits_y = (list(filter(str.isdecimal, n[1].group())) for n in (x, y))
                        status = "digits" if digits_x != digits_y else "different"
                        anchors = [
                            {"atom_id": u["atom_id"], "excerpt": u["text"][:96], "localization": "native"}
                            for u in (x[0], y[0])
                        ]
                        break
            if links and status != "same":
                page_links[i] = links
            if regions.get("region_gaps") and status == "same":
                status = "unverified"
        issues = {k: v.issues for k, v in (("base", a), ("other", b)) if v.issues}
        if any(
            issue["kind"] in {"grid_mismatch", "table_stream", "cell_conflict", "cell_unlinked"}
            for side in issues.values()
            for issue in side
        ):
            table_issue_pages += 1
        counts[status] += 1
        details.append(
            {
                "page_index": i,
                "status": status,
                **({"source_issue": issue} if issue else {}),
                **({"issues": issues} if issues else {}),
                **regions,
                "base": anchors[0],
                "other": anchors[1],
                **({"table_review": review} if review else {}),
                "engines": [sorted(a.engines), sorted(b.engines)],
            }
        )
    details.sort(
        key=lambda x: (
            {"digits": 0, "different": 1, "spacing": 2, "same": 4}.get(x["status"], 3),
            x["page_index"],
        )
    )
    for row in details[:MAX_DETAILS]:
        if row["status"] not in {"same", "digits", "different", "spacing"}:
            continue
        i = row["page_index"]
        left, right = (page_map[i] for page_map in pages)
        a, b = _reading(left, sources[0]), _reading(right, sources[1])
        if row["status"] != "same":
            row.update(_number_review(a, b, left, right, page_links.get(i, {})))
        if (
            not row.get("source_issue")
            and left.get("render_sha256")
            and left["render_sha256"] == right.get("render_sha256")
            and (amounts := cny_review(a.units, b.units))
        ):
            row["cny_review"] = amounts
    return {
        "status": "compared",
        "counts": dict(counts),
        **({"unconfirmed_changes": unconfirmed_changes} if unconfirmed_changes else {}),
        **({"table_issue_pages": table_issue_pages} if table_issue_pages else {}),
        **({"table_counts": dict(totals)} if totals else {}),
        "pages": details[:MAX_DETAILS],
        "omitted": max(0, len(details) - MAX_DETAILS),
    }
