"""Spatial + textual alignment of line candidates from several engines on one page.

Regions are seeded from the engine with the most localized lines. Other engines' lines are paired
one-to-one by IoU/overlap and text similarity (greedy by score, deterministic tie-break); a line that
splits a reference region attaches as an extra member, a line that spans several regions is marked
``merged`` (coverage only, never compared character-wise). Text-only members (no polygon) align by
text and carry weak evidence."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from statistics import median

from omniocr.domain.geometry import Point
from omniocr.domain.ir import Candidate
from omniocr.fusion.normalize import MAX_COMPARE_CHARS, comparison_text, similarity

MIN_IOU = 0.3
MIN_CONTAIN = 0.6
MIN_TEXT_ONLY_SIM = 0.8


@dataclass(frozen=True)
class RowEvidence:
    center: float | None = None
    anchors: tuple[tuple[str, float, float, float, float], ...] = ()


@dataclass(frozen=True)
class Member:
    candidate_id: str
    engine_id: str
    lineage: str | None
    text: str
    polygon: list[Point] | None
    order: int
    merged: bool = False
    native: bool = False
    evidence: RowEvidence | None = None

    @property
    def word_center(self) -> float | None:
        return self.evidence.center if self.evidence else None


@dataclass
class Region:
    region_id: str
    members: list[Member]
    basis: str  # "spatial" | "text_only" | "single"
    flags: list[str] = field(default_factory=list)

    @property
    def polygon(self) -> list[Point] | None:
        boxes = [_bbox(m.polygon) for m in self.members if m.polygon and not m.merged]
        if not boxes:
            return None
        x0, y0 = min(b[0] for b in boxes), min(b[1] for b in boxes)
        x1, y1 = max(b[2] for b in boxes), max(b[3] for b in boxes)
        return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]

    def engine_text(self, engine_id: str) -> tuple[str, list[str]] | None:
        """The engine's full text for this region (split pieces joined left-to-right)."""
        ms = [m for m in self.members if m.engine_id == engine_id and not m.merged]
        if not ms:
            return None
        if len(ms) > 1 and all(not m.polygon for m in ms):
            ms.sort(key=lambda m: m.order)
            return " ".join(m.text for m in ms), [m.candidate_id for m in ms]
        axis = 1 if "vertical_native" in self.flags else 0
        ms.sort(key=lambda m: (_bbox(m.polygon)[axis] if m.polygon else 0.0, m.order))
        out = ""
        for m in ms:
            if (
                out
                and out[-1].isascii()
                and out[-1].isalnum()
                and m.text[:1].isascii()
                and m.text[:1].isalnum()
            ):
                out += " "
            out += m.text
        return out, [m.candidate_id for m in ms]


def _bbox(poly: list[Point] | None) -> tuple[float, float, float, float]:
    assert poly
    xs, ys = [p[0] for p in poly], [p[1] for p in poly]
    return min(xs), min(ys), max(xs), max(ys)


def row_evidence(line: Candidate, words: list[Candidate]) -> RowEvidence | None:
    """One tall outlier can stretch a Tesseract row into its neighbours.
    Use a measured centre only when all words share a baseline. Never
    replace a candidate's polygon or derive a character box from the band.
    """
    if (
        line.engine_id != "E09"
        or line.localization != "native"
        or not line.polygon
        or not 4 <= len(words) <= 128
        or len(line.text) > MAX_COMPARE_CHARS
    ):
        return None
    x0, y0, x1, y1 = _bbox(line.polygon)
    if x1 - x0 < 3 * (y1 - y0):
        return None
    boxes = []
    for word in words:
        if (
            word.localization != "native"
            or not word.polygon
            or not word.text.strip()
            or word.granularity != "word"
            or word.attempt_id != line.attempt_id
            or word.page_index != line.page_index
            or word.engine_id != line.engine_id
        ):
            return None
        left, top, right, bottom = _bbox(word.polygon)
        if not (x0 <= left < right <= x1 and y0 <= top < bottom <= y1):
            return None
        boxes.append((left, top, right, bottom))
    if "".join(line.text.split()) != "".join("".join(w.text.split()) for w in words):
        return None
    heights = [b - t for _, t, _, b in boxes]
    normal = median(heights)
    if len(words) == 4 and max(heights) <= 1.5 * normal and y1 - y0 <= 1.5 * normal:
        return RowEvidence(anchors=tuple((w.text.strip(), *box) for w, box in zip(words, boxes, strict=True)))
    if max(heights) < 2.5 * normal or sum(h > 2.5 * normal for h in heights) > 1:
        return None
    centers = [(t + b) / 2 for _, t, _, b in boxes]
    center = median(centers)
    narrow = [box for box, h in zip(boxes, heights, strict=True) if h <= 1.5 * normal]
    if (
        len(narrow) < 3
        or max(abs(y - center) for y in centers) > normal / 2
        or min(b[0] for b in narrow) > x0 + normal
        or max(b[2] for b in narrow) < x1 - normal
    ):
        return None
    return RowEvidence(center=center)


def _area(b: tuple[float, float, float, float]) -> float:
    return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])


def _inter(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    return _area((max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])))


def _pair_score(m: Member, ref: Member) -> tuple[float, str] | None:
    sim, _ = similarity(m.text, ref.text)
    if m.polygon and ref.polygon:
        a, b = _bbox(m.polygon), _bbox(ref.polygon)
        inter = _inter(a, b)
        union = _area(a) + _area(b) - inter
        iou = inter / union if union > 0 else 0.0
        if iou >= MIN_IOU:
            return iou + 0.5 * sim, "spatial"
        return None
    if sim >= MIN_TEXT_ONLY_SIM:
        return sim, "text_only"
    return None


def _text_splits(regions: list[Region], members: list[Member]) -> dict[int, range]:
    """Match unique text-only rows to consecutive cells without guessing numeric boundaries."""
    if not regions or len(members) < 2 or any(m.polygon for m in members):
        return {}
    if any(r.polygon for r in regions):
        return {}
    rows = [comparison_text(r.members[0].text) for r in regions]
    cells = [comparison_text(m.text) for m in members]
    if not all(cells):
        return {}
    # Include literal spaces at every cell boundary. "12" + "34" never confirms "1234".
    stream = " ".join(cells)
    starts, ends = {}, {}
    offset = 0
    for i, cell in enumerate(cells):
        starts[offset] = i
        offset += len(cell)
        ends[offset] = i + 1
        offset += 1
    proposals: dict[int, range] = {}
    occupied: set[int] = set()
    overlaps: set[int] = set()
    for ri, row in enumerate(rows):
        if not 8 <= len(row) <= MAX_COMPARE_CHARS or " " not in row:
            continue
        pos = stream.find(row)
        if pos not in starts or pos + len(row) not in ends or stream.find(row, pos + 1) != -1:
            continue
        span = range(starts[pos], ends[pos + len(row)])
        if len(span) < 2 or len(span) > 128:
            continue
        overlaps.update(occupied.intersection(span))
        occupied.update(span)
        proposals[ri] = span
    return {ri: span for ri, span in proposals.items() if overlaps.isdisjoint(span)}


def align_page(page_index: int, by_engine: dict[str, list[Member]]) -> list[Region]:
    engines = sorted(by_engine, key=lambda e: (-sum(1 for m in by_engine[e] if m.polygon), e))
    if not engines:
        return []
    # Prefer full rows over isolated cells only when exact grouping is demonstrated.
    if len(engines) == 2 and len(by_engine[engines[0]]) > len(by_engine[engines[1]]):
        other = [Region("", [m], "single") for m in by_engine[engines[1]]]
        if _text_splits(other, by_engine[engines[0]]):
            engines.reverse()
    ref_engine = engines[0]
    regions = [Region(f"p{page_index}-r{i}", [m], "single") for i, m in enumerate(by_engine[ref_engine])]
    for eng in engines[1:]:
        members = by_engine[eng]
        splits = _text_splits(regions, members)
        used_m = {mi for span in splits.values() for mi in span}
        used_r = set(splits)
        for ri, span in splits.items():
            regions[ri].members.extend(members[mi] for mi in span)
            regions[ri].flags.append(f"split:{eng}")
            regions[ri].basis = "text_only"
        scored: list[tuple[float, int, int, str]] = []
        spanning = {
            mi for mi, m in enumerate(members) if (_split_or_merge(m, regions) or ("",))[0] == "merge"
        }
        for mi, m in enumerate(members):
            if mi in spanning or mi in used_m:
                continue
            for ri, r in enumerate(regions):
                ps = _pair_score(m, r.members[0])
                if ps is not None:
                    scored.append((ps[0], mi, ri, ps[1]))
        scored.sort(key=lambda t: (-t[0], t[1], t[2]))
        for _, mi, ri, basis in scored:
            if mi in used_m or ri in used_r:
                continue
            used_m.add(mi)
            used_r.add(ri)
            regions[ri].members.append(members[mi])
            regions[ri].basis = basis if regions[ri].basis != "text_only" else "text_only"
        for mi, m in enumerate(members):
            if mi in used_m:
                continue
            target = _split_or_merge(m, regions)
            if target is None:
                regions.append(Region(f"p{page_index}-r{len(regions)}", [m], "single"))
            elif target[0] == "split":
                r = regions[target[1][0]]
                r.members.append(m)
                r.flags.append(f"split:{eng}")
            else:
                for ri in target[1]:
                    regions[ri].members.append(Member(**{**m.__dict__, "merged": True}))
                    regions[ri].flags.append(f"merged:{eng}")
    n_ref = len(by_engine[ref_engine])
    ordered = regions[:n_ref]
    for extra in regions[n_ref:]:
        ordered.insert(_insert_at(ordered, extra), extra)
    for i, r in enumerate(ordered):
        r.region_id = f"p{page_index}-r{i}"
    return ordered


def _anchored_amounts(m: Member, regions: list[Region], ordered: list[int]) -> list[int]:
    """Resolve a conflicting label only for coverage, with three exact numeric
    anchors. Do not attach an omitted quantity or count this as agreement."""
    if not m.evidence or not m.evidence.anchors:
        return []
    matched = []
    for _word, x0, y0, x1, y1 in m.evidence.anchors:
        homes = []
        for i in ordered:
            ref = regions[i].members[0]
            left, top, right, bottom = _bbox(ref.polygon)
            if ref.native and left <= x0 < x1 <= right and top <= y0 < y1 <= bottom:
                homes.append(i)
        if len(homes) != 1:
            return []
        matched.append(homes[0])
    if len(set(matched)) != 4 or [i for i in ordered if i in matched] != matched:
        return []
    values = [regions[i].members[0].text.strip() for i in matched]
    if (
        not values[0].isdecimal()
        or not all(re.fullmatch(r"(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)\.[0-9]{2}", v) for v in values[2:])
        or not all(v.isalpha() and len(v) >= 2 for v in [values[1], m.evidence.anchors[1][0]])
        or any(values[i] != m.evidence.anchors[i][0] for i in (0, 2, 3))
    ):
        return []
    return matched


def _row_coverage(m: Member, regions: list[Region], cells: list[int]) -> list[int]:
    """A compact Tesseract row may occupy less than half the height of Mobile boxes.

    Require whole tokens in physical order. An omitted cell is allowed only when
    its identity is unique. Never attach the row to a cell it did not read.
    """
    if not 2 <= len(cells) <= 32 or len(m.text) > MAX_COMPARE_CHARS:
        return []
    ordered = sorted(cells, key=lambda i: _bbox(regions[i].members[0].polygon)[0])
    pieces = []
    right = None
    for i in ordered:
        ref = regions[i].members[0]
        box = _bbox(ref.polygon)
        if right is not None and box[0] < right:
            return []
        right = box[2]
        piece = comparison_text(ref.text)
        if not piece or len(piece) > MAX_COMPARE_CHARS:
            return []
        pieces.append(piece)
    text = comparison_text(m.text)

    def matches(skip: int) -> bool:
        cursor = 0
        for k, piece in enumerate(pieces):
            if k == skip:
                continue
            if not text.startswith(piece, cursor):
                return False
            cursor += len(piece)
            if text[cursor : cursor + 1] == " ":
                cursor += 1
        return cursor == len(text)

    # Numeric pairs can be a single split number and stay unresolved.
    if len(cells) == 2 and not (pieces[0].isdecimal() and pieces[1][0].isalpha() and len(pieces[1]) >= 2):
        return []
    if matches(-1):
        return ordered
    if len(cells) >= 4:
        omitted = [k for k in range(len(cells)) if matches(k)]
        if len(omitted) == 1:
            return [i for k, i in enumerate(ordered) if k != omitted[0]]
        if not omitted and len(ordered) in (4, 5):
            return _anchored_amounts(m, regions, ordered)
    return []


def _matches_row(text: str, cells: list[tuple[float, float, int, str]]) -> bool:
    """Only whitespace at cell boundaries may differ. Preserve numeric boundaries."""
    if not 2 <= len(cells) <= 128 or len(text) > MAX_COMPARE_CHARS:
        return False
    cells.sort()
    whole = comparison_text(text)
    cursor = 0
    right = cells[0][0]
    for left, end, _, raw in cells:
        if left < right or len(raw) > MAX_COMPARE_CHARS:
            return False
        part = comparison_text(raw)
        if not part or not whole.startswith(part, cursor):
            return False
        if cursor and whole[cursor - 1].isdigit() and part[0].isdigit():
            return False
        cursor += len(part)
        if whole.startswith(" ", cursor):
            cursor += 1
        right = end
    return cursor == len(whole)


def _split_or_merge(m: Member, regions: list[Region]) -> tuple[str, list[int]] | None:
    if not m.polygon:
        return None
    mb = _bbox(m.polygon)
    inside = []
    covering = []
    cells = []
    center = m.word_center if m.word_center is not None else (mb[1] + mb[3]) / 2
    # A tight baseline box can be much shorter than padded detector boxes. Compare
    # it against distinct, horizontally separated fragments from another engine.
    band = []
    height = mb[3] - mb[1]
    for ri, r in enumerate(regions):
        ref = r.members[0]
        # Earlier unmatched lines from this engine are not cross-engine anchors.
        if ref.engine_id == m.engine_id or not ref.polygon:
            continue
        rb = _bbox(ref.polygon)
        inter = _inter(mb, rb)
        if (
            inter > 0
            and (m.engine_id, m.lineage) == ("E09", "tesseract")
            and (ref.engine_id, ref.lineage) == ("E10", "ppocrv5-mobile")
            and min(mb[2], rb[2]) - max(mb[0], rb[0]) >= 0.5 * (rb[2] - rb[0])
            and min(mb[3], rb[3]) - max(mb[1], rb[1]) >= 0.8 * min(mb[3] - mb[1], rb[3] - rb[1])
            and rb[1] <= center <= rb[3]
        ):
            cells.append(ri)
        if inter <= 0:
            continue
        if height < rb[3] - rb[1]:
            overlap = min(mb[2], rb[2]) - max(mb[0], rb[0])
            if overlap >= MIN_CONTAIN * (rb[2] - rb[0]) and inter >= 0.85 * overlap * height:
                band.append((rb[0], rb[2], ri, ref.text))
        if _area(mb) > 0 and inter / _area(mb) >= MIN_CONTAIN:
            inside.append(ri)
        if _area(rb) > 0 and inter / _area(rb) >= MIN_CONTAIN:
            covering.append(ri)
    if len(cells) >= 2 and (matched := _row_coverage(m, regions, cells)):
        return "merge", matched
    if (
        m.word_center is not None
        and 3 <= len(cells) <= 32
        and set(cells) < set(covering)
        and all(
            (regions[ri].members[0].engine_id, regions[ri].members[0].lineage) == ("E10", "ppocrv5-mobile")
            for ri in covering
        )
    ):
        # The text can disagree inside this row. Require intact outer anchors,
        # and only narrow an existing multi-row merge, never add a vote.
        ordered = sorted(cells, key=lambda ri: _bbox(regions[ri].members[0].polygon)[0])
        refs = [regions[ri].members[0] for ri in ordered]
        boxes = [_bbox(ref.polygon) for ref in refs]
        first, last = comparison_text(refs[0].text), comparison_text(refs[-1].text)
        text = comparison_text(m.text)
        if (
            first.isdecimal()
            and len(last) >= 3
            and text.startswith(first)
            and text.endswith(last)
            and not text[len(first) : len(first) + 1].isdecimal()
            and text[: -len(last)].endswith(" ")
            and all(a[2] <= b[0] for a, b in zip(boxes, boxes[1:], strict=False))
        ):
            return "merge", ordered
    if len(band) > len(covering) and _matches_row(m.text, band):
        return "merge", [entry[2] for entry in band]
    if len(covering) >= 2:
        return "merge", covering
    if len(inside) == 1:
        return "split", inside
    return None


def _insert_at(ordered: list[Region], extra: Region) -> int:
    """Reference reading order is kept; a region only another engine saw goes before the first
    reference region that starts below it (unlocalized extras go last)."""
    poly = extra.polygon
    if poly is None:
        return len(ordered)
    y = _bbox(poly)[1]
    for i, r in enumerate(ordered):
        rp = r.polygon
        if rp is not None and _bbox(rp)[1] > y:
            return i
    return len(ordered)


def _padded_duplicate(
    line: Member,
    pieces: list[tuple[str, list[Point]]],
    targets: list[tuple[Region, tuple[float, float, float, float]]],
) -> Region | None:
    """A wide line box can include a blank column. Require a unique, verbatim word footprint."""
    if not line.polygon or len(line.text.strip()) < 4:
        return None
    parent = _bbox(line.polygon)
    boxes: list[tuple[float, float, float, float]] = []
    for text, poly in pieces:
        if not text.strip() or not poly:
            return None
        box = _bbox(poly)
        if not _area(box) or _inter(parent, box) < 0.95 * _area(box):
            return None
        if boxes and box[0] < boxes[-1][0]:
            return None
        boxes.append(box)
    footprint = _bbox([point for _, poly in pieces for point in poly])
    hits = [(r, b) for r, b in targets if _inter(footprint, b) > 0]
    if len(hits) != 1:
        return None
    region, target = hits[0]
    if (
        len(region.members) != 1
        or line.text != region.members[0].text
        or _area(parent) < 2 * _area(target)
        or _inter(footprint, target) < MIN_CONTAIN * _area(target)
        or any(_inter(b, target) < 0.95 * _area(b) for b in boxes)
    ):
        return None
    return region


def _overlapping_row(
    line: Member,
    pieces: list[tuple[str, list[Point]]],
    regions: list[Region],
    words: dict[str, list[tuple[str, list[Point]]]],
) -> list[Region]:
    """A second Tesseract baseline can repeat ink already covered by a taller row.

    Require the same previously merged row across every Paddle column, plus a
    complete verbatim anchor. Never turn two baselines into two votes.
    """
    if line.engine_id != "E09" or not line.polygon or not 3 <= len(pieces) <= 64:
        return []
    parent = _bbox(line.polygon)
    height = parent[3] - parent[1]
    if height <= 0 or _area(parent) <= 0:
        return []
    columns = []
    for region in regions:
        ref = region.members[0]
        if ref.engine_id != "E04" or not ref.polygon:
            continue
        target = _bbox(ref.polygon)
        if _inter(parent, target):
            columns.append((region, target))
    columns.sort(key=lambda pair: pair[1][0])
    parts: dict[int, str] = {}
    footprints: dict[int, list[tuple[float, float, float, float]]] = {}
    digit = None
    for text, poly in pieces:
        if not poly or not text.strip():
            return []
        box = _bbox(poly)
        if not _area(box) or _inter(parent, box) < 0.65 * _area(box):
            return []
        hits = [i for i, (_, b) in enumerate(columns) if _inter(box, b) >= 0.95 * _area(box)]
        if len(hits) != 1 or hits[0] < max(parts, default=-1):
            return []
        i = hits[0]
        footprints.setdefault(i, []).append(box)
        parts[i] = parts.get(i, "") + "".join(text.split())
        if any(ch.isnumeric() for ch in text):
            if digit is not None or len(text) != 1 or not text.isascii() or not text.isdigit():
                return []
            digit = (i, box)
    if len(parts) < 2:
        return []
    if digit and (
        any(c in line.text for c in "%％$¥￥€元圆角分")
        or parts[digit[0]][0] not in "0123456789"
        or any(c.isalnum() for c in parts[digit[0]][1:])
    ):
        return []
    chosen = [columns[i] for i in parts]
    if any(a[1][2] > b[1][0] for a, b in zip(chosen, chosen[1:], strict=False)):
        return []
    peers = {}
    for i in parts:
        r, _ = columns[i]
        ref = r.members[0]
        if len(ref.text.strip()) < 2 or any(ch.isnumeric() for ch in ref.text):
            return []
        matches = [m for m in r.members if m.engine_id == "E09" and m.merged and m.polygon]
        if len(matches) != 1:
            return []
        peers[matches[0].candidate_id] = matches[0]
    if len(peers) != 1:
        return []
    peer = next(iter(peers.values()))
    band = _bbox(peer.polygon)
    if band[3] - band[1] < 1.5 * height or _inter(band, parent) < 0.95 * _area(parent):
        return []
    witness = words.get(peer.candidate_id, [])
    if (
        len(peer.text) > MAX_COMPARE_CHARS
        or not 2 <= len(witness) <= 128
        or "".join(peer.text.split()) != "".join("".join(t.split()) for t, _ in witness)
    ):
        return []
    peer_boxes = [(t, _bbox(poly)) for t, poly in witness if poly and t.strip()]
    anchored = False
    for i, part in parts.items():
        r, target = columns[i]
        ref_text = "".join(r.members[0].text.split())
        # A tall witness can extend past the detector's padded boundary.
        # It must physically overlap the second baseline within every column.
        inside = [(t, b) for t, b in peer_boxes if _area(b) and _inter(target, b) >= MIN_CONTAIN * _area(b)]
        covered = sum(any(_inter(b, f) >= 0.5 * _area(f) for _, b in peer_boxes) for f in footprints[i])
        if not inside or covered * 2 <= len(footprints[i]):
            return []
        anchored |= ref_text in (part, "".join("".join(t.split()) for t, _ in inside))
        # A lone digit remains standalone unless the very same ink is a
        # multi-character word corroborated by both readers.
        if (
            digit
            and i == digit[0]
            and not any(
                len(t) >= 2
                and t.isalpha()
                and t in ref_text
                and _inter(target, b) >= 0.95 * _area(b)
                and _inter(b, digit[1]) >= 0.9 * _area(digit[1])
                for t, b in inside
            )
        ):
            return []
    return [r for r, _ in chosen] if anchored else []


_Target = tuple[Region, tuple[float, float, float, float]]


def _sparse_item_targets(targets: list[_Target]) -> list[_Target]:
    """An unnumbered receipt can lose the quantity column in one OCR pass."""
    if len(targets) != 4 or any(len(region.members) != 1 for region, _ in targets):
        return []
    label, quantity, first, second = [region.members[0].text for region, _ in targets]
    if not label.isalpha() or len(label) < 2:
        return []
    header = all(text.isalpha() for text in (quantity, first, second))
    if not header and not (
        re.fullmatch(r"[0-9]{1,9}", quantity)
        and all(re.fullmatch(r"[0-9]{1,12}\.[0-9]{2}", v) for v in (first, second))
    ):
        return []
    # The skipped box remains a single-source region. Every word in the row
    # must fit one of the other three boxes, including both amounts.
    return [targets[0], *targets[2:]]


def _measured_item_row(
    row: Member, pieces: list[tuple[str, list[Point]]], regions: list[Region]
) -> list[Region]:
    """Require literal cells and measured words, even when Han columns have no separator."""
    if row.engine_id != "E09" or not row.polygon or len(pieces) < 3:
        return []
    serial = pieces[0][0]
    numbered = bool(re.fullmatch(r"[1-9][0-9]{0,3}", serial))
    if not numbered and not serial.isalpha():
        return []
    band = _bbox(row.polygon)
    targets = []
    for region in regions:
        ref = region.members[0]
        if ref.engine_id == row.engine_id or not ref.polygon:
            continue
        rect = _bbox(ref.polygon)
        if _inter(band, rect) > 0:
            if ref.engine_id != "E04":
                return []
            targets.append((region, rect))
    if not 4 <= len(targets) <= len(pieces) + 1:
        return []
    targets.sort(key=lambda pair: pair[1][0])
    if any(a[1][2] >= b[1][0] for a, b in zip(targets, targets[1:], strict=False)):
        return []
    if not numbered:
        targets = _sparse_item_targets(targets)
        if not targets:
            return []
        refs = [r.members[0].text for r, _ in targets]
    else:
        # A separately recognized quantity must already agree in both engines.
        # Exclude it from the spanning evidence so it never receives a third vote.
        separate = len(targets[2][0].members) == 2
        if separate:
            quantity, bounds = targets.pop(2)
            left, right_reading = quantity.members
            if (
                right_reading.engine_id != row.engine_id
                or right_reading.merged
                or not right_reading.polygon
                or not re.fullmatch(r"[0-9]+", left.text)
                or left.text != right_reading.text
            ):
                return []
            own = _bbox(right_reading.polygon)
            if not _area(own) or min(_inter(own, bounds), _inter(own, band)) < 0.95 * _area(own):
                return []
        refs = [r.members[0].text for r, _ in targets]
        if (
            len(refs) < 4
            or any(len(r.members) != 1 for r, _ in targets)
            or not (re.fullmatch(serial + r"[:：)）、]{1,2}", refs[0]) or (separate and serial == refs[0]))
            or not any(c.isalpha() for c in refs[1])
            or sum(any(c.isdecimal() for c in t) for t in refs[2:]) < 2
        ):
            return []
        refs[0] = serial
    cursor = 0
    for value in refs:
        if cursor and row.text.startswith(" ", cursor):
            cursor += 1
        elif cursor and row.text[cursor - 1].isdecimal() and value[:1].isdecimal():
            return []
        if not value or not row.text.startswith(value, cursor):
            return []
        cursor += len(value)
    if cursor != len(row.text):
        return []
    # Every measured word must land in exactly its own column in reading order.
    # Do not strip separators, coerce money, or guess where adjacent numbers split.
    pos = 0
    right = band[0]
    for i, (_, rect) in enumerate(targets):
        start = pos
        while pos < len(pieces):
            word = _bbox(pieces[pos][1])
            if word[0] >= rect[2]:
                break
            if (
                word[0] < right
                or not _area(word)
                or _inter(word, band) < 0.95 * _area(word)
                or _inter(word, rect) < 0.95 * _area(word)
            ):
                return []
            right = word[2]
            pos += 1
        tokens = [t for t, _ in pieces[start:pos]]
        if not tokens or not all(tokens):
            return []
        if refs[i] != " ".join(tokens) and not (
            re.fullmatch(r"[\u3400-\u9fff]+", refs[i]) and refs[i] == "".join(tokens)
        ):
            return []
    return [r for r, _ in targets] if pos == len(pieces) else []


def attach_spanning_words(
    regions: list[Region], words: dict[str, list[tuple[str, list[Point]]]]
) -> list[Region]:
    """Keep a disputed row as evidence when its native words already have distinct homes.

    Only one engine may own the narrower boxes. A complete verbatim cell must anchor
    the match. A conflicting baseline also requires corroborated ink in every column.
    """
    retained = []
    for row in regions:
        m = row.members[0]
        pieces = words.get(m.candidate_id)
        if len(row.members) != 1 or not pieces or not m.polygon or not 2 <= len(pieces) <= 128:
            retained.append(row)
            continue
        if len(m.text) > MAX_COMPARE_CHARS:
            retained.append(row)
            continue
        compact = "".join(m.text.split())
        if not compact or compact != "".join("".join(t.split()) for t, _ in pieces):
            retained.append(row)
            continue
        covered = _overlapping_row(m, pieces, regions, words) or _measured_item_row(m, pieces, regions)
        if covered:
            for r in covered:
                r.members.append(Member(**{**m.__dict__, "merged": True}))
                r.flags.append("overlapping_row_conflict")
                if any(ch.isnumeric() for ch in m.text):
                    r.flags.append("critical_disagreement")
            continue
        if any(ch.isnumeric() for ch in m.text):
            retained.append(row)
            continue
        targets = []
        for r in regions:
            ref = r.members[0]
            if ref.engine_id == m.engine_id or not ref.polygon:
                continue
            if _inter(_bbox(m.polygon), _bbox(ref.polygon)) > 0:
                targets.append((r, _bbox(ref.polygon)))
        duplicate = _padded_duplicate(m, pieces, targets)
        if duplicate is not None:
            duplicate.members.append(Member(**{**m.__dict__, "merged": True}))
            duplicate.flags.append("padded_line_duplicate")
            continue
        if not 2 <= len(targets) <= len(pieces):
            retained.append(row)
            continue
        targets.sort(key=lambda pair: pair[1][0])
        parts = [""] * len(targets)
        previous = -1
        for text, poly in pieces:
            box = _bbox(poly)
            hits = [i for i, (_, b) in enumerate(targets) if _inter(box, b) >= 0.95 * _area(box)]
            if (
                not _area(box)
                or _inter(_bbox(m.polygon), box) < 0.95 * _area(box)
                or len(hits) != 1
                or hits[0] < previous
            ):
                break
            previous = hits[0]
            parts[previous] += "".join(text.split())
        else:
            refs = [r.members[0] for r, _ in targets]
            if (
                all(parts)
                and len({ref.engine_id for ref in refs}) == 1
                and not any(ch.isnumeric() for ref in refs for ch in ref.text)
                and all(
                    0 < len(part) <= 2 * len("".join(ref.text.split()))
                    for ref, part in zip(refs, parts, strict=True)
                )
                and all(a[1][2] <= b[1][0] for a, b in zip(targets, targets[1:], strict=False))
                and any(
                    len(t) >= 2 and "".join(ref.text.split()) == t for ref, t in zip(refs, parts, strict=True)
                )
            ):
                for r, _ in targets:
                    r.members.append(Member(**{**m.__dict__, "merged": True}))
                    r.flags.append("spanning_word_conflict")
                continue
        retained.append(row)
    return retained
