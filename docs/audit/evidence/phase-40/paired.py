"""Development-only paired measurement, using identical PDFs in every mode."""

import io
import json
import sys
import tempfile
from pathlib import Path

from sqlalchemy import select

from omniocr.app_context import build_context
from omniocr.data_factory.invoice import generate_invoice
from omniocr.data_factory.receipt import purchase_receipt
from omniocr.data_factory.synth import generate, ruled_table
from omniocr.identity.service import IdentityService
from omniocr.operations.template_route import catalog
from omniocr.storage.models import RevisionRow

docs = []
for i in range(3):
    docs.extend(
        [
            (generate(41570 + i, pages=2 if i == 2 else 1), "purchase_contract", ("contract_no", "amount")),
            (generate_invoice(41570 + i, rows=i + 2), "vat_invoice", ("invoice_no", "total")),
            (
                purchase_receipt(seed=760 + i, english=i == 2),
                "purchase_receipt",
                ("receipt_no", "subtotal", "total"),
            ),
        ]
    )
docs.append((ruled_table(41570), None, ()))
results = {"language": sys.argv[1], "split": "synthetic_dev", "catalog": catalog(), "runs": []}
with tempfile.TemporaryDirectory() as folder:
    ctx = build_context(Path(folder), profile="cpu")
    ids = IdentityService(ctx.db)
    admin = ids.authenticate(ids.bootstrap("paired").api_key)
    principal = ids.create_principal(admin, "operator", {"operator"})
    scope = ids.authenticate(ids.create_api_key(admin, principal))
    for native, dpi in [("auto", 200), ("off", 200), ("off", 250)]:
        rows = []
        for i, (doc, label, keys) in enumerate(docs):
            key = f"route-{native}-{dpi}-{i}"
            job = ctx.intake.submit(
                scope,
                "unknown.pdf",
                io.BytesIO(doc.pdf),
                key,
                {"languages": sys.argv[1], "auto_template": True, "native_text": native, "dpi": dpi},
            )
            ctx.runner().run_until_idle()
            with ctx.db.tenant_session(scope) as s:
                ir = s.scalar(select(RevisionRow.ir).where(RevisionRow.job_id == job.job_id))
            route = ir["template_route"]
            fields = {f["name"]: f for f in ir["fields"]}
            matches = []
            wrong = []
            uncited = []
            for k in keys:
                f = fields.get(k, {})
                value = f.get("normalized")
                if value is not None:
                    if value == doc.ground_truth["fields"][k].replace(",", "") and not f.get("evidence"):
                        uncited.append(k)
                    elif value == doc.ground_truth["fields"][k].replace(",", "") and f.get("evidence"):
                        matches.append(k)
                    else:
                        wrong.append(k)
            rows.append(
                dict(
                    source=doc.sha256,
                    expected=label,
                    selected=route["label"],
                    reason=route["reason"],
                    targets=list(keys),
                    exact_with_evidence=matches,
                    wrong_non_null=wrong,
                    uncited_exact=uncited,
                )
            )
        results["runs"].append(
            dict(
                native=native,
                dpi=dpi,
                matched=sum(r["expected"] == r["selected"] for r in rows),
                abstentions=sum(r["selected"] is None for r in rows),
                wrong_template=sum(bool(r["selected"]) and r["expected"] != r["selected"] for r in rows),
                targets=sum(len(r["targets"]) for r in rows),
                correct=sum(len(r["exact_with_evidence"]) for r in rows),
                uncited_exact=sum(len(r["uncited_exact"]) for r in rows),
                wrong=sum(len(r["wrong_non_null"]) for r in rows),
                rows=rows,
            )
        )
    ctx.db.dispose()
print(json.dumps(results, indent=2))
