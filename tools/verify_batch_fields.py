"""Verify a separately installed wheel on overlapping document and review scopes."""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient
from reportlab.pdfgen.canvas import Canvas

import omniocr
from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.identity.service import IdentityService
from omniocr.sdk import Client


def sample(path: Path, preferred: str) -> None:
    doc = Canvas(str(path), pagesize=(440, 460), invariant=1)
    for index, identifier in enumerate(("DOC-999", preferred, preferred), 1):
        doc.drawString(40, 405, "Supply agreement")
        doc.drawString(40, 350, "Contract No: " + identifier)
        doc.drawString(40, 305, "Date: 2024-02-29.")
        doc.drawString(40, 255, "Delivery terms apply to this signed schedule.")
        doc.drawString(40, 40, f"Schedule {index}")
        doc.showPage()
    doc.save()


def main() -> None:
    if not sys.flags.isolated or not Path(omniocr.__file__).resolve().is_relative_to(sys.prefix):
        raise RuntimeError("install the wheel in an isolated environment and run with python -I")
    with tempfile.TemporaryDirectory(prefix="batch-fields-") as tmp:
        root = Path(tmp)
        ctx = build_context(root / "app", profile="cpu", dsn=f"sqlite:///{root}/db")
        try:
            ids = IdentityService(ctx.db)
            admin = ids.authenticate(ids.bootstrap("batch-fields").api_key)
            op = ids.create_api_key(admin, ids.create_principal(admin, "upload", {"operator"}))
            key = ids.create_api_key(admin, ids.create_principal(admin, "audit", {"reviewer"}))
            samples = {root / "first.pdf": "DOC-421", root / "second.pdf": "DOC-742"}
            for path, number in samples.items():
                sample(path, number)
            with TestClient(create_app(ctx)) as http:
                client = Client(str(http.base_url), op, http=http)
                reviewer = Client(str(http.base_url), key, http=http)
                batch = client.submit_batch(
                    list(samples),
                    options={
                        "engines": ["E09"],
                        "languages": "eng",
                        "native_text": "auto",
                        "repair": "off",
                        "schema": {"template": "purchase_contract"},
                    },
                )
                assert len(batch["files"]) == 2 and batch["batch_id"]
                ctx.runner().run_until_idle(max_steps=80)
                reviewed = set()
                for file, expected in zip(batch["files"], samples.values(), strict=True):
                    job = file["job_id"]
                    assert client.job(job)["status"] == "succeeded"
                    result = client.result(job)
                    fields = {f["name"]: f for f in result["fields"]}
                    code = fields["contract_no"]
                    assert code["normalized"] == expected and len(code["alternatives"]) == 2
                    assert "FIELD_CONFLICT" in code["reasons"] and code["disposition"] == "needs_review"
                    assert fields["sign_date"]["normalized"] == "2024-02-29"
                    revision = result["revision"]
                    response = reviewer.field_reviews(job, revision=revision, field_path="contract_no")
                    (item,) = response["reviews"]
                    assert item["job_id"] == job and item["revision"] == revision
                    assert item["target"] == "field:contract_no"
                    assert not reviewer.field_reviews(job, revision=revision + 1, field_path="contract_no")[
                        "reviews"
                    ]
                    reviewed.add(item["id"])
                assert len(reviewed) == 2
                print("Installed wheel verified two independent jobs, six pages and two scoped reviews")
        finally:
            ctx.db.dispose()


if __name__ == "__main__":
    main()
