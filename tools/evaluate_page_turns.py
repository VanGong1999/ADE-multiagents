"""Paired visual OCR on rotated synthetic pages. Automatic or user-supplied rotation."""

import argparse
import hashlib
import json
from contextlib import closing
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import pypdfium2 as pdfium
from fastapi.testclient import TestClient
from PIL import Image

from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.data_factory.dataset import _render_page
from omniocr.data_factory.invoice import generate_invoice
from omniocr.data_factory.receipt import purchase_receipt
from omniocr.data_factory.synth import generate
from omniocr.identity.service import IdentityService
from omniocr.sdk import Client


def sample(pdf: bytes, extension: str, angle: int) -> bytes:
    buf = BytesIO()
    if extension == "pdf":
        with closing(pdfium.PdfDocument(pdf)) as doc:
            with closing(doc[0]) as page:
                page.set_rotation(angle)
            doc.save(buf)
    else:
        img = Image.fromarray(_render_page(pdf, 250))
        img.rotate(-angle, expand=True).save(buf, format=extension, quality=92)
    return buf.getvalue()


def score(result: dict[str, Any], label: str, truth: dict[str, str]) -> dict[str, Any]:
    fields = {f["name"]: f for f in result["fields"]}
    hits = []
    wrong = []
    for name, expected in truth.items():
        f = fields.get(name, {})
        if f.get("normalized") is None:
            continue
        if f["normalized"] != expected.replace(",", ""):
            wrong.append(name)
        elif f["evidence"] and all(e["page_index"] == 0 and e["polygon"] for e in f["evidence"]):
            hits.append(name)
    return dict(
        template=result["template_route"]["label"] == label,
        matched=hits,
        wrong=wrong,
        applied_turn=result["document"]["pages"][0].get("applied_turn", 0),
    )


def review_suggestions(
    http: TestClient, key: str, result: dict[str, Any], truth: dict[str, str]
) -> dict[str, bool]:
    """Score separately. A localized reread is not an extracted or accepted value."""
    headers = {"Authorization": f"Bearer {key}"}
    rows = http.get(
        "/api/v1/reviews",
        headers=headers,
        params={"job_id": result["job_id"], "status": "pending", "amount_alerts_only": True},
    )
    rows.raise_for_status()
    suggestions: dict[str, bool] = {}
    for item in rows.json()["reviews"]:
        name = item["target"].removeprefix("field:")
        if name not in truth:
            continue
        reply = http.post(
            f"/api/v1/documents/{result['document_id']}/evidence/query",
            headers=headers,
            json={"query": {"fields": [name]}, "review_item_id": item["id"]},
        )
        reply.raise_for_status()
        for hit in reply.json()["hits"]:
            if candidate := hit.get("amount_reread"):
                assert candidate["polygon"] and hit["page_index"] == 0
                assert name not in suggestions
                suggestions[name] = candidate["value"] == truth[name].replace(",", "")
    return suggestions


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--series", choices=("development", "replication", "confirmation"), default="development"
    )
    parser.add_argument("--automatic", action="store_true", help="Compare automatic orientation to no turns")
    parser.add_argument("--upright", action="store_true", help="Leave the same inputs upright as controls")
    args = parser.parse_args()
    if args.upright and not args.automatic:
        parser.error("--upright requires --automatic")
    rows: list[dict[str, Any]] = []
    with TemporaryDirectory() as tmp:
        ctx = build_context(Path(tmp), profile="cpu", dsn=f"sqlite:///{tmp}/jobs.db")
        ids = IdentityService(ctx.db)
        admin = ids.authenticate(ids.bootstrap("turns").api_key)
        key = ids.create_api_key(admin, ids.create_principal(admin, "turns", {"operator"}))
        reviewer = ids.create_api_key(admin, ids.create_principal(admin, "turns-reviewer", {"reviewer"}))
        with TestClient(create_app(ctx)) as http:
            sdk = Client(str(http.base_url), key, http=http)
            for i, ext in enumerate(("pdf", "png", "jpeg")):
                seed = (814501 if args.series == "development" else 947801) + i * 3
                if args.automatic and args.series == "replication":
                    seed = 526401 + i * 3
                if args.series == "confirmation":
                    seed = 731601 + i * 3
                for j, (doc, label, targets) in enumerate(
                    [
                        (generate(seed), "purchase_contract", ["contract_no", "amount"]),
                        (generate_invoice(seed + 1, rows=3), "vat_invoice", ["invoice_no", "total"]),
                        (
                            purchase_receipt(seed=seed + 2),
                            "purchase_receipt",
                            ["receipt_no", "subtotal", "total"],
                        ),
                    ]
                ):
                    angle = 0 if args.upright else (90, 180, 270)[(i + j) % 3]
                    data = sample(doc.pdf, ext, angle)
                    truth = {name: doc.ground_truth["fields"][name] for name in targets}
                    options = {
                        "auto_template": True,
                        "native_text": "off",
                        "languages": "auto",
                        "dpi": "auto",
                    }

                    def submit(image: bytes, filename: str, opts: dict[str, Any]) -> str:
                        return str(
                            sdk.submit(
                                image, filename=filename, options=opts, batch_key="turns-evaluation-01"
                            )["job_id"]
                        )

                    filename = f"turn-{seed + j}.{ext}"
                    job = submit(data, filename, options)
                    ctx.runner().run_until_idle()
                    before = sdk.result(job)
                    if args.automatic:
                        new = submit(data, filename, options | {"auto_orient": True})
                    else:
                        new = sdk.turn_pages(job, {0: 360 - angle})["job_id"]
                    ctx.runner().run_until_idle()
                    after = sdk.result(new)
                    page = after["document"]["pages"][0]
                    extra: dict[str, Any] = {}
                    if args.automatic:
                        diag = page["orientation"]
                        assert diag and page["applied_turn"] == (diag["clockwise"] or 0)
                        assert diag["original_sha256"] == before["document"]["pages"][0]["render_sha256"]
                        extra = dict(
                            orientation=diag,
                            expected_turn=(-angle) % 360,
                            correct_view=(page["applied_turn"] + angle) % 360 == 0,
                        )
                    else:
                        assert after["document_id"] == before["document_id"] and after["revision"] == 2
                        assert page["applied_turn"] == 360 - angle
                    rows.append(
                        dict(
                            **extra,
                            seed=seed + j,
                            extension=ext,
                            rotation=angle,
                            template=label,
                            targets=targets,
                            sha256=hashlib.sha256(data).hexdigest(),
                            advisory=review_suggestions(http, reviewer, after, truth),
                            before=score(before, label, truth),
                            after=score(after, label, truth),
                        )
                    )
        ctx.db.dispose()
    report = dict(
        series=args.series,
        advisory=dict(
            offered=sum(len(r["advisory"]) for r in rows),
            correct=sum(sum(r["advisory"].values()) for r in rows),
        ),
        scope="Synthetic paired controls in existing template families. CPU E09, native off. "
        + (
            "Automatic orientation. No target angle supplied."
            if args.automatic
            else "User-provided turns. No automatic detection or calibration."
        ),
        **(
            {"upright": args.upright, "correct_views": sum(r["correct_view"] for r in rows)}
            if args.automatic
            else {}
        ),
        rows=rows,
        targets=sum(len(row["targets"]) for row in rows),
        totals={
            k: dict(
                matched=sum(len(r[k]["matched"]) for r in rows),
                wrong=sum(len(r[k]["wrong"]) for r in rows),
                templates=sum(r[k]["template"] for r in rows),
            )
            for k in ("before", "after")
        },
    )
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
