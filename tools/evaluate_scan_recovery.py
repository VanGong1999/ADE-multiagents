"""Paired real CPU controls. Never sends truth to the OCR pipeline."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any

import cv2
from fastapi.testclient import TestClient

from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.cv import fixtures as fx
from omniocr.data_factory import dataset as ds
from omniocr.data_factory.synth import generate
from omniocr.domain.scan_recovery import LEGACY
from omniocr.identity.service import IdentityService
from omniocr.sdk import Client

if TYPE_CHECKING or not __package__:
    from evaluate_augment12 import OPTIONS, grade
else:
    from .evaluate_augment12 import OPTIONS, grade

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "web/src/assets/eval/augment12/results.json"
Record = dict[str, Any]


def samples(group: str) -> Iterator[tuple[bytes, Record, Record]]:
    if group == "development":
        rows = json.loads(BASE.read_bytes())["rows"]
        for seed in (570000, 570001, 570002):
            doc = generate(seed)
            source = ds._render_page(doc.pdf, 300)
            for row in rows:
                if row["source"] != seed:
                    continue
                data, gt, _ = ds._degrade(doc, row["variant"], seed, original=source)
                assert hashlib.sha256(data).hexdigest() == row["sha256"]
                yield data, gt, dict(source=seed, variant=row["variant"], before=row["fields"])
    else:
        for i, (dpi, font, length, angle) in enumerate(
            [(220, 13, 13, 2.5), (250, 15, 19, -4.0), (300, 14, 27, 6.5)]
        ):
            seed = 854020 + i
            doc = generate(seed, font_size=font)
            source = ds._render_page(doc.pdf, dpi)
            height = doc.ground_truth["pages"][0]["height_pt"]
            center = (0.245, (72 + 5 * font * 2 - 0.35 * font) / height)
            variants = {
                "original": source,
                "motion_blur": fx.motion_blur(source, length),
                "vertical": fx.motion_blur(source.transpose(1, 0, 2), length).transpose(1, 0, 2),
                "stamp": fx.stamp(source, color=(32, 32, 203), center=center),
                "rotation": fx.rotate_bound(source, angle)[0],
            }
            gt = doc.ground_truth
            for ln in gt["pages"][0]["lines"]:
                ln["visible"] = True
            for variant, img in variants.items():
                ok, png = cv2.imencode(".png", img)
                assert ok
                yield (
                    png.tobytes(),
                    gt,
                    dict(
                        source=seed,
                        variant=variant,
                        source_dpi=dpi,
                        font=font,
                        length=length if variant in ("motion_blur", "vertical") else None,
                        angle=angle if variant == "rotation" else None,
                    ),
                )


def totals(rows: list[Record]) -> Record:
    return {k: dict(Counter(s for r in rows for s in r[k].values())) for k in ("before", "after")} | dict(
        gained=sum(
            b != "exact" and r["after"][name] == "exact" for r in rows for name, b in r["before"].items()
        ),
        lost=sum(
            b == "exact" and r["after"][name] != "exact" for r in rows for name, b in r["before"].items()
        ),
    )


def run(folder: Path, group: str) -> Record:
    ctx = build_context(folder, profile="cpu", dsn=f"sqlite:///{folder}/jobs.db")
    ids = IdentityService(ctx.db)
    admin = ids.authenticate(ids.bootstrap("recovery").api_key)
    key = ids.create_api_key(admin, ids.create_principal(admin, "pair", {"operator"}))
    version = ctx.providers["E09"].version()
    original = json.loads(BASE.read_bytes())
    assert version == original["version"] and original["options"] == OPTIONS
    rows = []
    with TestClient(create_app(ctx)) as http:
        client = Client(str(http.base_url), key, http=http)
        for data, gt, row in samples(group):
            row["sha256"] = hashlib.sha256(data).hexdigest()
            for mode in ("before", "after"):
                if mode in row:
                    continue
                job = client.submit(
                    data,
                    filename="scan.png",
                    options=OPTIONS
                    | (
                        {"scan_recovery": True, "scan_recovery_version": LEGACY}
                        if mode == "after"
                        else {"scan_recovery": False}
                    ),
                    batch_key=f"scan-study-{group}-{mode}-{row['source']}",
                )
                ctx.runner().run_until_idle()
                status = client.job(job["job_id"])["status"]
                if status != "succeeded":
                    row[mode] = {"amount": "failed", "contract_no": "failed"}
                    row[f"{mode}_status"] = status
                    continue
                result = client.result(job["job_id"])
                row[mode] = grade(result, gt)
                if mode == "after":
                    decision = result["document"]["pages"][0]["deskew"]
                    row["recovery"] = decision["recovery"]
                    row["angle_ccw"] = decision["angle_ccw"]
                    row["input_sha256"] = decision["ocr_sha256"]
                    row["accepted"] = sum(f["disposition"] == "accepted" for f in result["fields"])
            rows.append(row)
            print(
                len(rows),
                row["variant"],
                row["before"],
                row["after"],
                (row.get("recovery") or {}).get("reason"),
                flush=True,
            )
    ctx.db.dispose()
    return dict(
        scope="synthetic CPU controls",
        group=group,
        method=LEGACY,
        version=version,
        options=OPTIONS,
        baseline_sha256=hashlib.sha256(BASE.read_bytes()).hexdigest() if group == "development" else None,
        rows=rows,
        totals=totals(rows),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("group", choices=["development", "confirmation"])
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("choose a fresh output path")
    cv2.setNumThreads(1)
    with TemporaryDirectory(prefix="paired-scan-") as tmp:
        report = run(Path(tmp), args.group)
    print(report["totals"])
    with args.output.open("x") as output:
        json.dump(report, output, indent=2)
        output.write("\n")
    assert all(r.get("accepted") == 0 and "before_status" not in r for r in report["rows"])
