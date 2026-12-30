"""Find a damaged invoice header. Only a fresh localized reading can supply the missing label."""

import re
from datetime import date

from omniocr.domain.ir import Atom, DocumentRevision

# Never concatenate digit fragments or fold unrelated Unicode symbols into digits.
FRAGMENT = re.compile(r"[发票要]?号码[：:]? *([0-9]{8,20})")
COMPLETE = re.compile(r"发票号码[：:] *([0-9]{8,20})")
_CODE = re.compile(r"发票代码[：:] *(?:[0-9]{10}|[0-9]{12})")
_DATE = re.compile(r"开?票日期[：:] *([0-9]{4})年([0-9]{1,2})月([0-9]{1,2})日")


def incomplete_header(rev: DocumentRevision) -> Atom | None:
    if len(rev.pages) != 1:
        return None
    lines = [a for a in rev.pages[0].atoms if a.kind == "line"]
    texts = [(a.text or "").strip() for a in lines]
    hits = [i for i, text in enumerate(texts) if "号码" in text]
    if len(hits) != 1 or not 0 < hits[0] < len(lines) - 1:
        return None
    i = hits[0]
    if not FRAGMENT.fullmatch(texts[i]) or not _CODE.fullmatch(texts[i - 1]):
        return None
    dt = _DATE.fullmatch(texts[i + 1])
    if not dt:
        return None
    try:
        date(int(dt[1]), int(dt[2]), int(dt[3]))
    except ValueError:
        return None
    boxes = []
    for a in lines[i - 1 : i + 2]:
        if not a.polygon or len(a.candidate_ids) != 1 or a.disposition.value != "provisional":
            return None
        xs, ys = zip(*a.polygon, strict=True)
        boxes.append((min(xs), min(ys), max(ys)))
    x, y, end = boxes[1]
    h = end - y
    if h <= 0 or any(
        abs(left - x) > h or not 0.5 * h <= bottom - top <= 2 * h for left, top, bottom in boxes
    ):
        return None
    if not (0 <= y - boxes[0][2] <= 2 * h and 0 <= boxes[2][1] - end <= 2 * h):
        return None
    return lines[i]
