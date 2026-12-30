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
    with TestClient(create_app(ctx)) as http:
        sdk = Client(str(http.base_url), operator, http=http)
        jobs = [
            sdk.submit(
                generate(seed, figure_jpeg=data.tobytes()).pdf,
                filename=mode + ".pdf",
                options={
                    "engines": ["E09"],
                    "languages": "auto",
                    "native_text": mode,
                    "schema": {"template": "purchase_contract"},
                },
            )
            for mode, seed in [("auto", 5), ("off", 15)]
        ]
        ctx.runner().run_until_idle(max_steps=150)

        def pending():
            r = http.get(
                "/api/v1/jobs",
                params={"include_review_counts": True, "source_conflicts_only": True},
                headers=headers,
            )
            r.raise_for_status()
            return r.json()["jobs"]

        report = {"scope": "synthetic PDFs + E09 CPU", "runs": []}
        for job, count in zip(jobs, [2, 1], strict=True):
            jid = job["job_id"]
            result = sdk.result(jid)
            trace = http.get(f"/api/v1/jobs/{jid}/trace", headers=headers).json()
            nodes = trace["nodes"]
            outcomes = next(n["page_outcomes"] for n in nodes if n["stage"] == "reconcile")
            owners = [n["stage"] for n in nodes if n["assignment"]["commit_owner"]]
            assert owners == ["finalize"] and outcomes[0]["sources"] == count
            report["runs"].append(
                {
                    "outcomes": outcomes,
                    "agents": [n["assignment"]["agent"] for n in nodes],
                    "committers": owners,
                }
            )
        (match,) = pending()
        jid = jobs[0]["job_id"]
        assert match["job_id"] == jid and match["pending_ocr_pages"] == 1
        did = sdk.result(jid)["document_id"]
        (item,) = http.get(
            "/api/v1/reviews", params={"job_id": jid, "source_conflicts_only": True}, headers=headers
        ).json()["reviews"]
        url = "/api/v1/reviews/" + item["id"]
        tag = http.get(url, headers=headers).headers["etag"]
        for limit in [1, 50]:
            r = http.post(
                f"/api/v1/documents/{did}/evidence/query",
                headers=headers,
                json={"review_item_id": item["id"], "query": {"adjacent": 1, "limit": limit}},
            )
            r.raise_for_status()
            receipt = r.json()
            decision = http.post(
                url + "/decisions",
                headers={**headers, "If-Match": tag},
                json={"decision": "accept", "receipt_id": receipt["receipt_id"]},
            )
            if limit == 1:
                assert decision.json().get("code") == "EVIDENCE_NOT_OBSERVED", decision.status_code
                report["partial_decision"] = decision.status_code
            else:
                assert decision.status_code == 201 and decision.json()["status"] == "resolved"
                report["complete_decision"] = decision.status_code
                report["required_reading_counts"] = [
                    len(h["readings"]) for h in receipt["hits"] if h["review_required"]
                ]
        assert pending() == []
        report["pending_conflict_jobs_after"] = len(pending())
        print(json.dumps(report, indent=2))
    ctx.db.dispose()
