"""Evaluate original OmniOCR batches against the first ten XFUND v1 Chinese validation forms.

Keep the public source archive, labels and unreviewed result bundles local. Emit counts only.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import zipfile
from collections import Counter
from pathlib import Path
from typing import Any

from omniocr.domain.geometry import BBox, polygon_bbox
from omniocr.domain.ir import DocumentRevision
from omniocr.evaluation.cer import edit_ops

LABEL_SHA = "b11140881255916a16670ea5006295d0185b8376287aa4aa76ae4e1107f61e3d"
ZIP_SHA = "a30e6e5c274ea8236c9b00c46ab96d59829a5bcd08baee966fa433028b644456"
COUNT = 10


def region(box: BBox | None, labels: list[BBox]) -> int | None:
    """Assign each reading at most once by geometry, never by the expected string."""
    if box is None or not box.area:
        return None
    matches = []
    for i, target in enumerate(labels):
        width = min(box.xmax, target.xmax) - max(box.xmin, target.xmin)
        height = min(box.ymax, target.ymax) - max(box.ymin, target.ymin)
        if width > 0 and height > 0 and width * height >= box.area / 2:
            matches.append((width * height, target.iou(box), i))
    return max(matches)[2] if matches else None


def compare(
    labels: list[dict[str, Any]],
    readings: list[tuple[BBox | None, str]],
    details: list[dict[str, Any]] | None = None,
) -> Counter[str]:
    boxes = [polygon_bbox([tuple(row["box"][:2]), tuple(row["box"][2:])]) for row in labels]
    groups = [list[str]() for _ in boxes]
    assigned: list[list[BBox]] = [[] for _ in boxes]
    counts: Counter[str] = Counter()
    for box, text in readings:
        i = region(box, boxes)
        if i is None:
            counts["unassigned_chars"] += len(text)
            counts["unassigned_units"] += 1
        else:
            groups[i].append(text)
            assert box is not None
            assigned[i].append(box)
        if details is not None and i is None:
            details.append(
                {"box": list(box.model_dump().values()) if box else None, "kind": "extra", "hyp": text}
            )
    for row, group, target, hits in zip(labels, groups, boxes, assigned, strict=True):
        # Each reading was assigned to at most one target. Never synthesize a
        # larger box around split lines or choose a match based on OCR text.
        best = max((b.iou(target) for b in hits), default=0.0)
        located = best >= 0.5
        ref, hyp = row["text"], "".join(group)
        # A wider OCR line may contain this string without establishing a precise region.
        spans = not hyp and any(b and b.iou(target) > 0 and ref in text for b, text in readings)
        if details is not None:
            details.append(
                {
                    "box": row["box"],
                    "kind": row["label"],
                    "ref": ref,
                    "hyp": hyp,
                    "spans": spans,
                    "iou": best,
                    "read_boxes": [[b.xmin, b.ymin, b.xmax, b.ymax] for b in hits],
                }
            )
        s, d, ins = edit_ops(ref, hyp)
        counts.update(
            regions=1,
            chars=len(ref),
            substitutions=s,
            deletions=d,
            insertions=ins,
            exact=int(ref == hyp),
            missing=int(not hyp),
            missing_with_overlapping_text=int(spans),
            split=int(len(group) > 1),
            assigned=int(bool(hits)),
            iou50=int(located),
            exact_iou50=int(located and ref == hyp),
            exact_low_iou=int(not located and ref == hyp),
        )
        counts[row["label"] + "_iou50"] += int(located)
        counts[row["label"] + "_regions"] += 1
        counts[row["label"] + "_exact"] += int(ref == hyp)
    return counts


def sources(folder: Path, prepare: Path | None = None) -> dict[str, Any]:
    labels = (folder / "zh.val.json").read_bytes()
    with (folder / "zh.val.zip").open("rb") as stream:
        archive_hash = hashlib.file_digest(stream, "sha256").hexdigest()
    if hashlib.sha256(labels).hexdigest() != LABEL_SHA or archive_hash != ZIP_SHA:
        raise ValueError("Expected the original XFUND v1 Chinese validation files")
    records = json.loads(labels)["documents"][:COUNT]
    if prepare is not None:
        prepare.mkdir(parents=True, exist_ok=False)
    refs = {}
    with zipfile.ZipFile(folder / "zh.val.zip") as archive:
        for record in records:
            name = record["img"]["fname"]
            image = archive.read(name)
            if prepare is not None:
                (prepare / name).write_bytes(image)
            digest = hashlib.sha256(image).hexdigest()
            refs[digest] = record
    if len(refs) != COUNT:
        raise ValueError("Duplicate or missing reference")
    return refs


def localization(labels: list[dict[str, Any]], doc: DocumentRevision) -> dict[str, Counter[str]]:
    """Compare raw and published boxes separately against the same form regions."""
    buckets: dict[str, list[BBox | None]] = {}
    for candidate in doc.candidates:
        if candidate.page_index != doc.pages[0].page_index:
            raise ValueError("Candidate page mismatch")
        key = f"candidate/{candidate.engine_id}/{candidate.granularity}"
        buckets.setdefault(key, []).append(polygon_bbox(candidate.polygon) if candidate.polygon else None)
    for atom in doc.pages[0].atoms:
        if atom.is_text_unit:
            key = f"output/{atom.granularity}"
            buckets.setdefault(key, []).append(polygon_bbox(atom.polygon) if atom.polygon else None)
    targets = [polygon_bbox([tuple(row["box"][:2]), tuple(row["box"][2:])]) for row in labels]
    report = {}
    for key, boxes in buckets.items():
        peaks: dict[int, float] = {}
        for box in boxes:
            i = region(box, targets)
            if i is not None and box is not None:
                peaks[i] = max(peaks.get(i, 0.0), box.iou(targets[i]))
        report[key] = Counter(
            pages=1,
            readings=len(boxes),
            unlocated=sum(b is None for b in boxes),
            assigned_regions=len(peaks),
            iou50=sum(v >= 0.5 for v in peaks.values()),
        )
    return report


def score(folder: Path, output: Path, review: dict[str, Any] | None = None) -> dict[str, Any]:
    refs = sources(folder)
    total: Counter[str] = Counter()
    pages = {}
    buckets: dict[str, Counter[str]] = {}
    for path in sorted(output.glob("*/result.json")):
        doc = DocumentRevision.model_validate(json.loads(path.read_bytes())["document"])
        if doc.revision != 1 or len(doc.pages) != 1 or doc.source_sha256 not in refs:
            raise ValueError("Unexpected, revised or duplicate source")
        ref = refs.pop(doc.source_sha256)
        page = doc.pages[0]
        if (
            page.outcome != "ok"
            or page.applied_turn
            or (page.deskew and page.deskew.angle_ccw)
            or (page.width_px, page.height_px) != (ref["img"]["width"], ref["img"]["height"])
        ):
            raise ValueError("Expected an intact page in original image coordinates")
        units = sorted((a for a in page.atoms if a.is_text_unit), key=lambda a: a.reading_order)
        details: list[dict[str, Any]] = []
        result = compare(
            ref["document"],
            [(polygon_bbox(a.polygon) if a.polygon else None, a.text) for a in units],
            details,
        )
        if review is not None:
            review[ref["id"]] = details
        for key, stats in localization(ref["document"], doc).items():
            buckets.setdefault(key, Counter()).update(stats)
        total.update(result)
        pages[ref["id"]] = {
            "engines": sorted({c.engine_id for c in doc.candidates}),
            "counts": dict(result),
        }
    if refs:
        raise ValueError(f"Missing {len(refs)} original sources")
    errors = sum(total[k] for k in ("substitutions", "deletions", "insertions", "unassigned_chars"))
    return {
        "dataset": "XFUND v1 zh.val 0-9",
        "labels_sha256": LABEL_SHA,
        "zip_sha256": ZIP_SHA,
        "counts": dict(total),
        "spatial_cer": errors / total["chars"],
        "region_exact_rate": total["exact"] / total["regions"],
        "localization_vs_form_regions": {
            key: {**stats, "regions": total["regions"], "recall_iou50": stats["iou50"] / total["regions"]}
            for key, stats in buckets.items()
        },
        "pages": pages,
    }


def write_review(dataset: Path, output: Path, runs: list[dict[str, Any]]) -> None:
    """Embed only verified public images and escaped, inert readings in a local comparison."""
    pages = []
    with zipfile.ZipFile(dataset / "zh.val.zip") as z:
        for index in range(COUNT):
            name = f"zh_val_{index}"
            image = base64.b64encode(z.read(name + ".jpg")).decode("ascii")
            pages.append(dict(name=name, image=image, runs=[r[name] for r in runs]))
    template = Path(__file__).with_suffix(".html").read_text(encoding="utf-8")
    data = json.dumps(pages, ensure_ascii=True).replace("<", r"\u003c")
    with open(output, "x", encoding="utf-8", opener=lambda name, flags: os.open(name, flags, 0o600)) as out:
        out.write(template.replace("__PAGES__", data))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument(
        "--prepare", action="store_true", help="Write the ten pinned images to a new directory"
    )
    parser.add_argument("--html", type=Path, help="New local offline review file")
    parser.add_argument("--compare", type=Path, help="Second result directory for the HTML review")
    args = parser.parse_args()
    if (args.compare and not args.html) or (args.prepare and args.html):
        parser.error("Use --compare with --html, separately from --prepare")
    if args.prepare:
        sources(args.dataset, args.output)
    else:
        review: dict[str, Any] = {}
        report = score(args.dataset, args.output, review)
        if args.html:
            runs = [review]
            if args.compare:
                other: dict[str, Any] = {}
                report = {"A": report, "B": score(args.dataset, args.compare, other)}
                runs.append(other)
            write_review(args.dataset, args.html, runs)
        print(json.dumps(report, indent=2, sort_keys=True))
