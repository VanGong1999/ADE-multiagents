"""Replay fixed synthetic raster pairs using local CPU only. Emit an auditable development result."""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

import cv2

from omniocr.evaluation.paired import grade, summarize
from omniocr.evaluation.tiles import OVERLAP, TILE, experiment


def main() -> None:
    cv2.setNumThreads(1)
    folder = Path("docs/audit/evidence/phase-38")
    images = Path("web/src/assets/eval")
    low, high = [json.loads((folder / f"paired{suffix}.json").read_bytes()) for suffix in ("", "-300")]
    rows = []
    for a, b in zip(low["pages"], high["pages"], strict=True):
        if a["source"] != b["source"] or a["id"] != b["id"] or a["reference"] != b["reference"]:
            raise ValueError("pair identity")
        n = a["id"]
        paths = [images / f"p{n}-{dpi}.png" for dpi in (200, 300)]
        for path, page in zip(paths, (a, b), strict=True):
            if hashlib.sha256(path.read_bytes()).hexdigest() != page["raster"]:
                raise ValueError("raster identity")
        start = time.monotonic()
        row = experiment(paths[0], paths[1], n != 4)
        row.update(
            id=n,
            status="failed" if row["failed"] else "ok",
            ms=round(1000 * (time.monotonic() - start)),
            source=a["source"],
        )
        row.update(grade(a["reference"], row["text"]))
        print(
            n,
            row["calls"],
            row["duplicates"],
            row["uncertain"],
            round(row["cer"], 4),
            row["missing"],
            row["extra"],
        )
        rows.append(row)
    result = {
        "scope": "offline_real",
        "engine": "E09",
        "dataset": "synthetic-development",
        "tile": TILE,
        "overlap": OVERLAP,
        "pages": rows,
        "summary": summarize(rows),
    }
    print(result["summary"])
    (folder / "tiled.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
