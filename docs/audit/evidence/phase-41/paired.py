"""Paired mixed-document evaluation. Synthetic dev only. First-stage choices are scored separately."""

from pathlib import Path
from tempfile import TemporaryDirectory
from contextlib import closing
from io import BytesIO
import json

import pypdfium2 as pdfium
from sqlalchemy import select

from omniocr.app_context import build_context
from omniocr.data_factory.invoice import generate_invoice
from omniocr.data_factory.receipt import purchase_receipt
from omniocr.data_factory.synth import SynthDoc, generate
from omniocr.identity.service import IdentityService
from omniocr.operations.splits import SplitRequest
from omniocr.operations.template_route import catalog
from omniocr.storage.models import RevisionRow


def packet(parts):
    buffer = BytesIO()
    with closing(pdfium.PdfDocument.new()) as out:
        for part, _, _ in parts:
            with closing(pdfium.PdfDocument(part.pdf)) as source:
                out.import_pages(source)
        out.save(buffer)
    return SynthDoc(buffer.getvalue(), {})


groups = []
for n in range(3):
    parts = [
        (purchase_receipt(seed=6713 + n * 2), "purchase_receipt", ["receipt_no", "subtotal", "total"]),
        (purchase_receipt(seed=6714 + n * 2), "purchase_receipt", ["receipt_no", "subtotal", "total"]),
        (generate(60441 + n), "purchase_contract", ["contract_no", "amount"]),
        (generate_invoice(60441 + n, rows=n + 2), "vat_invoice", ["invoice_no", "total"]),
    ]
    parts = parts[n:] + parts[:n]
    groups.append((packet(parts), parts))

report = {"split": "synthetic_dev", "catalog": catalog(), "runs": []}
with TemporaryDirectory() as temp:
    ctx = build_context(Path(temp), profile="cpu")
    ids = IdentityService(ctx.db)
    admin = ids.authenticate(ids.bootstrap("paired").api_key)
    scope = ids.authenticate(ids.create_api_key(admin, ids.create_principal(admin, "worker", {"operator"})))

    def load(job):
        with ctx.db.tenant_session(scope) as s:
            return s.scalars(select(RevisionRow).where(RevisionRow.job_id == job.job_id)).one()

    for native, dpi in [("auto", 200), ("off", 200), ("off", 250)]:
        rows = []
        for i, (doc, parts) in enumerate(groups):
            key = f"mixed-{i}-{native}-{dpi}"
            job = ctx.intake.submit(
                scope,
                "source.pdf",
                BytesIO(doc.pdf),
                key,
                {"languages": "chi_sim", "auto_template": True, "native_text": native, "dpi": dpi},
            )
            ctx.runner().run_until_idle()
            source = load(job)
            assert not source.ir["fields"]
            votes = source.ir["template_route"]["pages"]
            # Ground truth boundaries simulate a user checking the pages.
            request = SplitRequest(
                revision=1,
                revision_sha256=source.ir_sha256,
                ranges=[dict(start=j, end=j + 1, template=item[1]) for j, item in enumerate(parts)],
            )
            split = ctx.intake.reprocess(scope, job.document_id, "split-" + key, split=request)
            ctx.runner().run_until_idle()
            result = load(split).ir
            fields = {f["name"]: f for f in result["fields"]}
            for j, (part, label, targets) in enumerate(parts):
                prefix = f"records[{j}]."
                matches = []
                wrong = []
                uncited = []
                for name in targets:
                    f = fields.get(prefix + name, {})
                    value = f.get("normalized")
                    if value is None:
                        continue
                    if value != part.ground_truth["fields"][name].replace(",", ""):
                        wrong.append(name)
                    elif not f["evidence"]:
                        uncited.append(name)
                    elif all(e["page_index"] == j for e in f["evidence"]):
                        matches.append(name)
                rows.append(
                    dict(
                        source=doc.sha256,
                        page=j,
                        expected=label,
                        proposed=votes[j]["label"],
                        targets=targets,
                        matched=matches,
                        wrong=wrong,
                        uncited=uncited,
                        foreign=sum(
                            e["page_index"] != j
                            for path, f in fields.items()
                            if path.startswith(prefix)
                            for e in f["evidence"]
                        ),
                    )
                )
        run = dict(
            native=native,
            dpi=dpi,
            labels=sum(r["expected"] == r["proposed"] for r in rows),
            wrong_labels=sum(bool(r["proposed"]) and r["expected"] != r["proposed"] for r in rows),
            foreign=sum(r["foreign"] for r in rows),
            rows=rows,
        )
        for name in ("targets", "matched", "wrong", "uncited"):
            run[name] = sum(len(r[name]) for r in rows)
        report["runs"].append(run)
    ctx.db.dispose()
print(json.dumps(report, indent=2))
