"""Reproduce an occluded total and check the independent missing-value decision."""

import json
import tempfile
from pathlib import Path

import cv2
import numpy as np
from fastapi.testclient import TestClient

from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.data_factory.dataset import _degrade
from omniocr.data_factory.synth import generate
from omniocr.identity.service import IdentityService
from omniocr.sdk import Client

png, truth, degradation = _degrade(generate(421002), "occlude", 421002)
line = next(row for row in truth["pages"][0]["lines"] if row["text"].startswith("金额："))
image = cv2.imdecode(np.frombuffer(png, dtype=np.uint8), cv2.IMREAD_COLOR)
xs, ys = zip(*line["polygon_px"], strict=True)
crop = image[int(min(ys)) : int(max(ys)), int(min(xs)) : int(max(xs))]
with tempfile.TemporaryDirectory() as tmp:
    ctx = build_context(Path(tmp), profile="cpu", dsn=f"sqlite:///{tmp}/jobs.db")
    ids = IdentityService(ctx.db)
    admin = ids.authenticate(ids.bootstrap("occluded").api_key)
    operator = ids.create_api_key(admin, ids.create_principal(admin, "upload", {"operator"}))
    reviewers = [
        {
            "Authorization": "Bearer "
            + ids.create_api_key(admin, ids.create_principal(admin, name, {"reviewer"}))
        }
        for name in ("first", "second")
    ]
    with TestClient(create_app(ctx)) as http:
        sdk = Client(str(http.base_url), operator, http=http)
        job = sdk.submit(
            png,
            filename="scan.png",
            options={
                "mode": "balanced",
                "dpi": 200,
                "languages": "auto",
                "native_text": "off",
                "schema": {"template": "purchase_contract"},
            },
        )
        ctx.runner().run_until_idle(max_steps=100)
        jid = job["job_id"]
        result = sdk.result(jid)
        field = next(f for f in result["fields"] if f["name"] == "amount")
        assert field["raw"] is None and not field["evidence"]
        repairs = http.get(f"/api/v1/jobs/{jid}/repairs?detail=summary", headers=reviewers[0]).json()[
            "machine"
        ]
        rows = http.get("/api/v1/reviews", params={"job_id": jid}, headers=reviewers[0]).json()["reviews"]
        item = next(
            row
            for row in rows
            if row["target"] == "field:amount" and "FIELD_NOT_FOUND" in row["reason_codes"]
        )
        url = "/api/v1/reviews/" + item["id"]
        outcomes = []
        for headers in reviewers:
            info = http.get(url, headers=headers)
            assert info.json()["missing_source"] and info.json()["requires_second_review"]
            receipt = http.post(
                f"/api/v1/documents/{result['document_id']}/evidence/query",
                headers=headers,
                json={"review_item_id": item["id"], "query": {"fields": ["amount"], "pages": [0]}},
            ).json()
            assert receipt["hits"] and receipt["regions"]
            selected = http.post(
                f"/api/v1/documents/{result['document_id']}/evidence/query",
                headers=headers,
                json={
                    "review_item_id": item["id"],
                    "gap_index": 0,
                    "query": {"fields": ["amount"], "pages": [0]},
                },
            ).json()
            assert selected["regions"] == [receipt["regions"][0]] and not selected["hits"]
            body = {"receipt_id": receipt["receipt_id"]}
            h = {**headers, "If-Match": info.headers["etag"]}

            def decide(h=h, body=body, **decision):
                return http.post(url + "/decisions", headers=h, json=body | decision)

            assert decide(decision="accept").status_code == 422
            assert decide(decision="correct", value="123").status_code == 409
            body["receipt_id"] = selected["receipt_id"]
            response = decide(decision="reject")
            assert response.status_code == 201
            outcomes.append(response.json()["status"])
        assert outcomes == ["awaiting_second_review", "resolved"]
        reviewed = http.get(f"/api/v1/jobs/{jid}/result?view=reviewed", headers=reviewers[1]).json()
        missing = next(f for f in reviewed["fields"] if f["name"] == "amount")
        assert missing["raw"] is None and missing["disposition"] == "missing"
        print(
            json.dumps(
                dict(
                    scope="synthetic contract_scan-421002-occlude, CPU E09",
                    mask=degradation["params"],
                    line_box=[min(xs), min(ys), max(xs), max(ys)],
                    amount_line_solid_fraction=float(np.mean(np.all(crop == 30, axis=2))),
                    line_visible=line["visible"],
                    repair_exit=repairs["exit_reason"],
                    repair_steps=[(a["action"], a["status"], a["reason"]) for a in repairs["attempts"]],
                    verified_region=selected["regions"][0]["polygon"],
                    diagnoses=[d["kind"] for d in repairs["diagnoses"]],
                    browsed_lines=len(receipt["hits"]),
                    accept_http=422,
                    uncited_correction_http=409,
                    stages=outcomes,
                    amount=missing["raw"],
                    status=missing["disposition"],
                ),
                indent=2,
            )
        )
    ctx.db.dispose()
