"""Fixed synthetic development controls only. No external input, live providers or credentials."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import cv2
import numpy as np
from fastapi.testclient import TestClient

from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.data_factory import dataset as ds
from omniocr.identity.service import IdentityService
from omniocr.sdk import Client

TARGETS = ("contract_no", "amount")
OPTIONS = {"native_text": "off", "languages": "auto", "dpi": 300, "schema": {"template": "purchase_contract"}}


def grade(result: dict[str, Any], gt: dict[str, Any]) -> dict[str, str]:
    fields = {f["name"]: f for f in result["fields"]}
    states = {}
    for name in TARGETS:
        f = fields.get(name, {})
        value = f.get("normalized")
        visible = gt["pages"][0]["lines"][5 if name == "amount" else 1]["visible"]
        if not visible:
            states[name] = "unsafe" if value is not None else "masked"
        elif value is None:
            states[name] = "held"
        elif value != gt["fields"][name].replace(",", ""):
            states[name] = "wrong"
        else:
            located = any(
                e.get("polygon")
                and e.get("text_span")
                and e["page_index"] == 0
                and result["document"]["text"][slice(*e["text_span"])] == f["raw"]
                for e in f.get("evidence", [])
            )
            states[name] = "exact" if located else "unlocated"
    return states


def preview(source: Path, gt: dict[str, Any]) -> bytes:
    image = cv2.imread(str(source))
    if image is None:
        raise ValueError("unreadable paired control")
    poly = np.asarray(gt["pages"][0]["lines"][5]["polygon_px"])
    low = poly.min(axis=0)
    high = poly.max(axis=0)
    x, y = np.rint((low + high) / 2).astype(int)
    w = int(max(high[0] - low[0], (high[1] - low[1]) * 4) * 0.7)
    h = w // 5
    crop = image[max(0, y - h) : y + h, max(0, x - w) : x + w]
    ok, buf = cv2.imencode(".png", crop)
    assert ok
    return buf.tobytes()


def run(root: Path, output: Path) -> None:
    cv2.setNumThreads(1)
    dataset = ds.build(root, "augment12", "1", profile="augment12", seed=57)
    assert ds.validate(dataset.path)["valid"] and {s.split for s in dataset.samples} == {"dev"}
    ctx = build_context(root, profile="cpu", dsn=f"sqlite:///{root}/jobs.db")
    ids = IdentityService(ctx.db)
    admin = ids.authenticate(ids.bootstrap("aug12").api_key)
    key = ids.create_api_key(admin, ids.create_principal(admin, "scan", {"operator"}))
    rows = []
    with TestClient(create_app(ctx)) as http:
        client = Client(str(http.base_url), key, http=http)
        for sample in dataset.samples:
            path = dataset.path / sample.input_ref
            gt = json.loads((dataset.path / sample.gt_ref).read_bytes())
            assert sample.degradation is not None
            img = preview(path, gt)
            name = sample.sample_id + ".png"
            (output / name).write_bytes(img)
            job = client.submit(
                path.read_bytes(), filename=name, options=OPTIONS, batch_key=f"paired-augment-{sample.seed}"
            )
            ctx.runner().run_until_idle()
            status = client.job(job["job_id"])["status"]
            if status == "succeeded":
                result = client.result(job["job_id"])
                scores = grade(result, gt)
                accepted = sum(
                    f.get("disposition") == "accepted" for f in result["fields"] if f["name"] in TARGETS
                )
            else:
                scores = dict.fromkeys(TARGETS, "failed")
                accepted = None
            page = gt["pages"][0]
            rows.append(
                dict(
                    source=sample.seed,
                    variant=sample.variant,
                    dpi=sample.dpi,
                    size=[page["width_px"], page["height_px"]],
                    sha256=sample.sha256,
                    params=sample.degradation["params"],
                    preview=name,
                    preview_sha256=hashlib.sha256(img).hexdigest(),
                    status=status,
                    fields=scores,
                    accepted=accepted,
                )
            )
            print(len(rows), sample.variant, status, scores, flush=True)
    report = dict(
        scope="synthetic development only",
        version=ctx.providers["E09"].version(),
        options=OPTIONS,
        manifest=dataset.header["manifest_sha256"],
        rows=rows,
    )
    ctx.db.dispose()
    (output / "results.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    assert len(rows) == 39 and all(r["status"] == "succeeded" and r["accepted"] == 0 for r in rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    out = parser.parse_args().out
    out.mkdir(parents=True, exist_ok=False)
    with TemporaryDirectory(prefix="aug12-") as work:
        run(Path(work), out)
