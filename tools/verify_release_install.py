"""Exercise an installed candidate without access to the checkout or profile secrets.

Run with the wheel environment's python -I from an empty directory.
"""

from __future__ import annotations

import hashlib
import json
import sys
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient

import omniocr
from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.data_factory.invoice import generate_invoice
from omniocr.data_factory.synth import generate
from omniocr.exports.service import verify_zip
from omniocr.identity.service import IdentityService
from omniocr.sdk import Client


def main() -> None:
    if not sys.flags.isolated or not Path(omniocr.__file__).resolve().is_relative_to(sys.prefix):
        raise RuntimeError("a clean wheel environment with python -I is required")
    with tempfile.TemporaryDirectory(prefix="release-") as tmp:
        root = Path(tmp)
        ctx = build_context(root, profile="cpu", dsn=f"sqlite:///{root}/test.db")
        try:
            ids = IdentityService(ctx.db)
            admin = ids.authenticate(ids.bootstrap("candidate").api_key)
            key = ids.create_api_key(admin, ids.create_principal(admin, "operator", {"operator"}))
            with TestClient(create_app(ctx)) as http:
                sdk = Client(str(http.base_url), key, http=http)
                documents = [
                    (generate(78022, pages=2), "purchase_contract", "verify", 250),
                    (generate_invoice(78023, rows=2), "vat_invoice", "auto", 300),
                ]
                jobs = {}
                for doc, template, policy, dpi in documents:
                    ticket = sdk.submit(
                        doc.pdf,
                        filename="同名文件.pdf",
                        batch_key="candidate-mixed-78",
                        options={
                            "schema": {"template": template},
                            "engines": ["E09"],
                            "dpi": dpi,
                            "mode": "audit" if policy == "verify" else "balanced",
                            "native_text": policy,
                            "repair": "off",
                            "languages": "eng",
                        },
                    )
                    jobs[ticket["job_id"]] = hashlib.sha256(doc.pdf).hexdigest()
                ctx.runner().run_until_idle(max_steps=80)
                sources = []
                for jid, digest in jobs.items():
                    assert sdk.job(jid)["status"] == "succeeded"
                    assert sdk.result(jid)["document"]["source_sha256"] == digest
                    response = http.get(
                        f"/api/v1/jobs/{jid}/trace?detail=operator",
                        headers={"Authorization": "Bearer " + key},
                    )
                    response.raise_for_status()
                    (node,) = (n for n in response.json()["nodes"] if n["stage"] == "recognize")
                    assert all(row["has_receipt"] for row in node["recognition_sources"])
                    sources.append(sorted(row["engine"] for row in node["recognition_sources"]))
                assert sources == [["E09", "E09", "PDF_TEXT", "PDF_TEXT"], ["PDF_TEXT"]]
                archive = sdk.export_batch(list(jobs), require_latest=True, workbook_locale="zh-CN")
                manifest = verify_zip(archive)
                assert [item["job_id"] for item in manifest["files"]] == list(jobs)
                assert manifest["workbook"]["locale"] == "zh-CN"
                print(json.dumps({"documents": len(jobs), "sources": sources, "batch_verified": True}))
        finally:
            ctx.db.dispose()


if __name__ == "__main__":
    main()
