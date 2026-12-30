"""Exercise line comparison on a synthetic hybrid PDF under the CPU profile."""

import json
import tempfile
from pathlib import Path

import cv2
import numpy as np
from fastapi.testclient import TestClient

from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.data_factory.synth import generate
from omniocr.identity.service import IdentityService
from omniocr.sdk import Client

with tempfile.TemporaryDirectory() as tmp:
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
    example = generate(5, figure_jpeg=data.tobytes())
    with TestClient(create_app(ctx)) as http:
        sdk = Client(str(http.base_url), operator, http=http)
        job = sdk.submit(
            example.pdf,
            filename="annex.pdf",
            options={
                "engines": ["E09"],
                "languages": "auto",
                "schema": {"template": "purchase_contract"},
            },
        )
        ctx.runner().run_until_idle(max_steps=100)
        result = sdk.result(job["job_id"])
        reviews = http.get("/api/v1/reviews", params={"job_id": job["job_id"]}, headers=headers)
        reviews.raise_for_status()
        trace = http.get(f"/api/v1/jobs/{job['job_id']}/trace", headers=headers).json()
        nodes = trace["nodes"]
        outcomes = next(n["page_outcomes"] for n in nodes if n["stage"] == "reconcile")
        conflicts = [r for r in reviews.json()["reviews"] if "OCR_SOURCE_CONFLICT" in r["reason_codes"]]
        report = {
            "scope": "synthetic hybrid PDF, native layer + E09 CPU",
            "outcomes": outcomes,
            "agents": [n["assignment"]["agent"] for n in nodes],
            "committers": [n["stage"] for n in nodes if n["assignment"]["commit_owner"]],
            "conflicts": len(conflicts),
        }
        assert report["committers"] == ["finalize"]
        assert outcomes[0]["sources"] == 2
        assert len(conflicts) == sum(row.get("comparison") == "conflict" for row in outcomes)
        for conflict in conflicts:
            evidence = http.post(
                f"/api/v1/documents/{result['document_id']}/evidence/query",
                headers=headers,
                json={"review_item_id": conflict["id"], "query": {"adjacent": 1}},
            )
            evidence.raise_for_status()
            receipt = evidence.json()
            assert receipt["coverage"]["complete"] and receipt["hits"]
            report["lines_returned"] = len(receipt["hits"])
            report["readings_per_line"] = [len(h["readings"]) for h in receipt["hits"]]
        print(json.dumps(report, indent=2))
    ctx.db.dispose()
