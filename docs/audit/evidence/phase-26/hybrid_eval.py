"""Exercise line comparison on a synthetic hybrid PDF under the CPU profile."""

import argparse
import json
import tempfile
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np
from fastapi.testclient import TestClient

from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.data_factory.synth import generate
from omniocr.fusion.arbitrate import arbitrate
from omniocr.identity.service import IdentityService
from omniocr.sdk import Client
from phase5_eval import score_transcript

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--baseline", action="store_true", help="Disable only the trusted layer tie-break")
parser.add_argument("--extra", action="store_true", help="Run a disjoint set of synthetic seeds")
args = parser.parse_args()
seeds = list(range(2601, 2613)) if args.extra else [5, 15, 25, 35, 45, 55]
policy = (
    patch("omniocr.pipeline.runner.arbitrate", side_effect=lambda region, **_: arbitrate(region))
    if args.baseline
    else nullcontext()
)
with tempfile.TemporaryDirectory() as tmp, policy:
    ctx = build_context(Path(tmp), profile="cpu", dsn=f"sqlite:///{tmp}/jobs.db")
    ids = IdentityService(ctx.db)
    admin = ids.authenticate(ids.bootstrap("conflict").api_key)
    operator = ids.create_api_key(admin, ids.create_principal(admin, "upload", {"operator"}))
    reviewer = ids.create_api_key(admin, ids.create_principal(admin, "review", {"reviewer"}))
    headers = {"Authorization": f"Bearer {reviewer}"}
    image = np.full((220, 320, 3), 200, np.uint8)
    cv2.rectangle(image, (30, 30), (290, 190), (70, 90, 110), -1)
    ok, data = cv2.imencode(".jpg", image)
    assert ok

    rows = []
    with TestClient(create_app(ctx)) as http:
        sdk = Client(str(http.base_url), operator, http=http)
        for seed in seeds:
            example = generate(seed, figure_jpeg=data.tobytes())
            job = sdk.submit(
                example.pdf,
                filename=f"hybrid-{seed}.pdf",
                options={
                    "engines": ["E09"],
                    "languages": "auto",
                    "schema": {"template": "purchase_contract"},
                },
            )
            ctx.runner().run_until_idle(max_steps=100)
            result = sdk.result(job["job_id"])
            score = score_transcript(str(seed), example.ground_truth, result).items[0]
            assert result["document"]["pages"][0]["page_class"] == "hybrid"
            trace = http.get(f"/api/v1/jobs/{job['job_id']}/trace", headers=headers).json()
            page = next(n["page_outcomes"] for n in trace["nodes"] if n["stage"] == "reconcile")[0]
            assert page["sources"] == 2
            amount = next(f for f in result["fields"] if f["name"] == "amount")
            rows.append(
                {
                    "seed": seed,
                    "sha256": example.sha256,
                    "errors": score.errors,
                    "chars": score.n,
                    "amount_matches": amount["normalized"]
                    == example.ground_truth["fields"]["amount"].replace(",", ""),
                    "comparison": page["comparison"],
                    "amount_disposition": amount["disposition"],
                }
            )
    ctx.db.dispose()
    print(
        json.dumps(
            {
                "scope": "hybrid development, synthetic, E09 and trusted native layer",
                "trusted_layer_tiebreak": not args.baseline,
                "micro_cer": sum(r["errors"] for r in rows) / sum(r["chars"] for r in rows),
                "rows": rows,
            },
            indent=2,
        )
    )
